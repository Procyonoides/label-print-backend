"""import_excel.py — isi database dari Excel TEMPLATE BARCODE GENAP & PECAHAN.

Pakai (venv aktif, di folder label-print-backend):
    python import_excel.py                 # pakai file default di ../template-excel/
    python import_excel.py --genap A.xlsx --pecahan B.xlsx

Isi tabel data (barcodes, sizes, colors, models, productions) DIHAPUS dulu lalu diisi ulang.
Template desain, pengguna & sesi login tidak disentuh. Sebelum menghapus, database lama
di-backup otomatis ke data/backups/.

Barcode disimpan APA ADANYA (kolom "barcode riil"), tidak dihitung ulang, karena barcode lama
sudah terdaftar di sistem scan. Rumus hanya dipakai untuk menghitung status (cocok/beda) di laporan.
"""
import argparse
import collections
import contextlib
import re
import sqlite3
import time
from datetime import datetime
from pathlib import Path

from openpyxl import load_workbook
from sqlalchemy import delete, insert

from db import (BACKUP_DIR, DATA_TABLES, DB_PATH, BarcodeRow, ColorRow, ModelRow, ProductionRow, Session,
                SizeRow, engine, init_db, now_iso)

EXCEL_DIR = Path(__file__).parent.parent / "template-excel"
DEFAULT_GENAP = EXCEL_DIR / "TEMPLATE BARCODE GENAP RBG.xlsx"
DEFAULT_PECAHAN = EXCEL_DIR / "TEMPLATE BARCODE PECAHAN RBG.xlsx"
BATCH = 5000                      # jumlah baris per INSERT (lebih cepat daripada satu per satu)
BAD_BARCODES = {"", "#N/A", "0"}  # isi barcode riil yang dianggap kosong/rusak

# Kolom sheet LIST (0 = kolom A)
L_PROD, L_PROD_CODE = 0, 1
L_MODEL, L_MODEL_CODE, L_MODEL_LONG = 3, 4, 5
L_COLOR, L_COLOR_CODE, L_COLOR_LONG = 6, 7, 8
L_SIZE, L_SIZE_CODE = 9, 10


def text(v) -> str:
    """Isi sel → teks rapi. 17.0 → '17', spasi di awal/akhir dibuang, kosong → ''."""
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


def number(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def qty_code(size: str, qty: int) -> str:
    """Satuan barcode pecahan: 1 digit kalau angka size ≥ 10 dan ada huruf T (10T, 10TK), selain itu 2 digit."""
    m = re.match(r"\d+", size)
    if m and int(m.group()) >= 10 and "T" in size.upper():
        return str(qty)
    return str(qty).zfill(2)


def read_list(path: Path):
    """Baca sheet LIST → dict production / model / color / size."""
    wb = load_workbook(path, read_only=True, data_only=True)
    out = {"prod": {}, "model": {}, "color": {}, "size": {}}
    for r in wb["LIST"].iter_rows(min_row=2, values_only=True):
        cell = lambda i: text(r[i]) if len(r) > i else ""   # noqa: E731
        if cell(L_PROD) and cell(L_PROD_CODE):
            out["prod"].setdefault(cell(L_PROD), cell(L_PROD_CODE))
        if cell(L_MODEL) and cell(L_MODEL_CODE):
            out["model"].setdefault(cell(L_MODEL), (cell(L_MODEL_CODE), cell(L_MODEL_LONG) or None))
        if cell(L_COLOR) and cell(L_COLOR_CODE):
            out["color"].setdefault(cell(L_COLOR), (cell(L_COLOR_CODE), cell(L_COLOR_LONG) or None))
        if cell(L_SIZE) and cell(L_SIZE_CODE):
            out["size"].setdefault(cell(L_SIZE), cell(L_SIZE_CODE))
    wb.close()
    return out


def read_data(path: Path, kind: str):
    """Baca semua sheet DATA … → baris dict untuk tabel barcodes."""
    wb = load_workbook(path, read_only=True, data_only=True)
    pecahan = kind == "P"
    for ws in wb.worksheets:
        if not ws.title.upper().startswith("DATA"):
            continue
        category = ws.title[4:].strip()   # "DATA GOODSOLE (RETURN)" → "GOODSOLE (RETURN)"
        rows = ws.iter_rows(values_only=True)
        header = [text(h).lower() for h in next(rows)]
        col = {name: i for i, name in enumerate(header) if name}
        for r in rows:
            get = lambda name: r[col[name]] if name in col and col[name] < len(r) else None   # noqa: E731
            model = text(get("model"))
            if not model:   # baris judul kategori ("IP", "PHYLON", …) & baris kosong
                continue
            yield {
                "kind": kind,
                "category": category,
                "production": text(get("production")),
                "model": model,
                "color": text(get("color")),
                "size": text(get("label size")),
                "qty": number(get("label quantity")),
                "item": text(get("item")) or None,
                "paint": text(get("paint")) or None,
                "barcode": text(get("barcode riil")),
                # dipakai untuk laporan saja (tidak disimpan)
                "_code_qty": text(get("# code quantity")) if pecahan else None,
            }
    wb.close()


def backup_db():
    """Salin database sekarang ke data/backups/ sebelum isinya dihapus."""
    if not DB_PATH.exists():
        return None
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    dst = BACKUP_DIR / f"label-sebelum-import-excel-{datetime.now():%Y%m%d-%H%M%S}.db"
    with contextlib.closing(sqlite3.connect(DB_PATH)) as src, contextlib.closing(sqlite3.connect(dst)) as out:
        src.backup(out)
    return dst


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--genap", type=Path, default=DEFAULT_GENAP)
    ap.add_argument("--pecahan", type=Path, default=DEFAULT_PECAHAN)
    args = ap.parse_args()
    t0 = time.time()
    print(f"Database : {DB_PATH}")

    bk = backup_db()   # sebelum init_db, supaya database baru (kosong) tidak ikut di-backup
    if bk:
        print(f"Backup   : {bk}")
    init_db()

    # ---- 1. Daftar kode dari sheet LIST (GENAP diutamakan, PECAHAN menambah yang belum ada) ----
    print("Membaca LIST GENAP…")
    lg = read_list(args.genap)
    print("Membaca LIST PECAHAN… (file besar, ±40 detik)")
    lp = read_list(args.pecahan)

    report = collections.Counter()
    conflicts = []
    for key in ("prod", "model", "color"):
        for name, val in lp[key].items():
            if name not in lg[key]:
                lg[key][name] = val
                report[f"{key} hanya di LIST PECAHAN"] += 1
            elif (lg[key][name] if key == "prod" else lg[key][name][0]) != (val if key == "prod" else val[0]):
                conflicts.append((key, name, lg[key][name], val))

    sizes = {}   # label → [code_genap, code_pecahan, sort]
    for i, (label, code) in enumerate(lg["size"].items()):
        sizes[label] = [code, None, i]
    for label, code in lp["size"].items():
        sizes.setdefault(label, [None, None, len(sizes)])[1] = code

    # ---- 2. Isi tabel ----
    with Session(engine) as s:
        for table in DATA_TABLES:   # kosongkan dulu (urutan: barcodes dulu)
            model_cls = {"barcodes": BarcodeRow, "sizes": SizeRow, "colors": ColorRow,
                         "models": ModelRow, "productions": ProductionRow}[table]
            s.execute(delete(model_cls))
        s.execute(insert(ProductionRow), [{"name": n, "code": c} for n, c in lg["prod"].items()])
        s.execute(insert(ModelRow), [{"name": n, "code": c, "long_name": ln} for n, (c, ln) in lg["model"].items()])
        s.execute(insert(ColorRow), [{"name": n, "code": c, "long_name": ln} for n, (c, ln) in lg["color"].items()])
        s.execute(insert(SizeRow), [{"label": n, "code_genap": g, "code_pecahan": p, "sort": i}
                                    for n, (g, p, i) in sizes.items()])

        stamp = now_iso()
        per_cat = collections.Counter()
        examples = collections.defaultdict(list)

        def check(row):
            """Bandingkan barcode riil dengan rumus (untuk laporan)."""
            prod = lg["prod"].get(row["production"])
            model = lg["model"].get(row["model"])
            color = lg["color"].get(row["color"])
            size = sizes.get(row["size"])
            code_size = size and (size[0] if row["kind"] == "G" else size[1])
            missing = [n for n, v in (("production", prod), ("model", model), ("warna", color), ("size", code_size)) if not v]
            if row["barcode"] in BAD_BARCODES:
                return "barcode kosong/#N/A"
            if missing:
                return "tidak ada di LIST: " + ", ".join(missing)
            calc = prod + model[0] + color[0] + code_size
            if row["kind"] == "P":
                if row["qty"] is None:
                    return "qty kosong"
                calc += qty_code(row["size"], row["qty"])
            return "cocok rumus" if calc == row["barcode"] else "beda dari rumus"

        for kind, path in (("G", args.genap), ("P", args.pecahan)):
            print(f"Membaca data {'GENAP' if kind == 'G' else 'PECAHAN'}…")
            batch = []
            for row in read_data(path, kind):
                status = check(row)
                report[f"{kind}: {status}"] += 1
                if status != "cocok rumus" and len(examples[(kind, status)]) < 5:
                    examples[(kind, status)].append(
                        f"{row['category']} | {row['production']} | {row['model']} | {row['color']} | "
                        f"{row['size']} | qty {row['qty']} | {row['barcode'] or '(kosong)'}")
                if row["barcode"] in BAD_BARCODES:
                    row["barcode"] = ""
                row.pop("_code_qty")
                row["created_at"], row["created_by"] = stamp, "import"
                per_cat[(kind, row["category"])] += 1
                batch.append(row)
                if len(batch) >= BATCH:
                    s.execute(insert(BarcodeRow), batch)
                    batch.clear()
            if batch:
                s.execute(insert(BarcodeRow), batch)
        s.commit()

    # ---- 3. Laporan ----
    print("\n================ HASIL IMPORT ================")
    print(f"productions : {len(lg['prod'])}")
    print(f"models      : {len(lg['model'])}")
    print(f"colors      : {len(lg['color'])}")
    print(f"sizes       : {len(sizes)}")
    for kind in ("G", "P"):
        total = sum(v for (k, _), v in per_cat.items() if k == kind)
        print(f"\nbarcodes {'GENAP' if kind == 'G' else 'PECAHAN'}: {total:,}")
        for (k, cat), n in per_cat.items():
            if k == kind:
                print(f"   {cat:<20} {n:>8,}")
        for key, n in sorted(report.items()):
            if key.startswith(kind + ":"):
                print(f"   - {key[3:]:<40} {n:>8,}")
    print()
    for key, n in sorted(report.items()):
        if "LIST" in key:
            print(f"{key}: {n}")
    if conflicts:
        print(f"\nKode beda antara LIST GENAP & PECAHAN ({len(conflicts)}), dipakai versi GENAP:")
        for c in conflicts[:10]:
            print("   ", c)
    print("\nContoh baris yang tidak cocok rumus (barcode tetap disimpan apa adanya):")
    for (kind, status), ex in examples.items():
        print(f"  [{kind}] {status}")
        for e in ex:
            print("     ", e)
    size_mb = DB_PATH.stat().st_size / 1024 / 1024
    print(f"\nUkuran database: {size_mb:.1f} MB · selesai dalam {time.time() - t0:.0f} detik")


if __name__ == "__main__":
    main()
