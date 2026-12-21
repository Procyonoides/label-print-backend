"""Import Excel TEMPLATE BARCODE (GENAP / PECAHAN) → database.

Dipakai halaman Data (upload lewat api_import.py, semua pengguna) dan import_excel.py (terminal).

Keputusan user 2026-12-21 ("Plan A"): Excel = sumber utama data.
- Import file GENAP  → SEMUA baris genap diganti isi file itu (begitu juga PECAHAN → baris pecahan).
- Sheet LIST → kode production / model / warna / size ditambah atau diperbarui. Nama yang tidak ada
  di file tetap disimpan (tidak dipakai = tidak berpengaruh), brand model tetap.
- Barcode disimpan APA ADANYA (kolom "barcode riil") karena barcode lama sudah terdaftar di sistem scan.

Alur, supaya PC lain tidak macet selama ±1 menit membaca Excel:
1. check_file() : buka sekilas → jenis (G/P) + daftar sheet DATA; tolak file yang bukan template.
2. stage()      : baca LIST & semua sheet DATA ke database SEMENTARA (file terpisah). Lambat, tapi
                  database utama tidak dikunci sama sekali.
3. apply()      : backup otomatis, lalu SATU transaksi singkat: upsert kode, hapus baris jenis itu,
                  salin baris baru dari database sementara. PC lain menunggu sebentar (bukan error).
"""
import re
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from openpyxl import load_workbook

from db import BACKUP_DIR, DB_PATH, now_iso

BATCH = 5000                      # baris per INSERT
BAD_BARCODES = {"", "#N/A", "0"}  # isi "barcode riil" yang dianggap kosong/rusak → disimpan ''
REQUIRED = {"model", "color", "label size", "barcode riil"}
KEEP_IMPORT_BACKUPS = 5           # backup "sebelum import" ±120 MB per file → simpan 5 terakhir saja

# Kolom sheet LIST (0 = kolom A)
L_PROD, L_PROD_CODE = 0, 1
L_MODEL, L_MODEL_CODE, L_MODEL_LONG = 3, 4, 5
L_COLOR, L_COLOR_CODE, L_COLOR_LONG = 6, 7, 8
L_SIZE, L_SIZE_CODE = 9, 10

KIND_NAME = {"G": "GENAP", "P": "PECAHAN"}
Progress = Callable[[str, int], None]   # (pesan, jumlah baris terbaca)


class ExcelError(ValueError):
    """File tidak bisa diimport; pesannya untuk ditampilkan ke pengguna."""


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


def _open(path: Path):
    try:
        return load_workbook(path, read_only=True, data_only=True)
    except Exception:
        raise ExcelError("Bukan file Excel (.xlsx) yang bisa dibaca")


def _header(ws) -> list[str]:
    first = next(ws.iter_rows(max_row=1, values_only=True), ())
    return [text(h).lower() for h in first]


# ---------- 1. Cek file ----------

def check_file(path: Path) -> dict:
    """Jenis file (G/P), kategori (nama sheet DATA tanpa "DATA "), perkiraan jumlah baris."""
    wb = _open(path)
    try:
        if "LIST" not in wb.sheetnames:
            raise ExcelError("Sheet LIST tidak ada, ini bukan file TEMPLATE BARCODE")
        categories, rows, pecahan = [], 0, False
        for ws in wb.worksheets:
            if not ws.title.upper().startswith("DATA"):
                continue
            header = set(_header(ws))
            if not REQUIRED <= header:
                continue
            categories.append(ws.title[4:].strip())
            rows += max((ws.max_row or 1) - 1, 0)
            pecahan = pecahan or "# code quantity" in header
        if not categories:
            raise ExcelError("Tidak ada sheet DATA … dengan kolom model, color, label size, barcode riil")
        return {"kind": "P" if pecahan else "G", "categories": categories, "rowsEstimate": rows}
    finally:
        wb.close()


# ---------- 2. Baca ke database sementara ----------

def read_list(path: Path) -> dict:
    """Sheet LIST → {prod: {nama: kode}, model/color: {nama: (kode, nama panjang)}, size: {label: kode}}."""
    wb = _open(path)
    out = {"prod": {}, "model": {}, "color": {}, "size": {}}
    try:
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
    finally:
        wb.close()
    return out


def read_data(path: Path, kind: str):
    """Semua sheet DATA … → baris (tuple) untuk tabel barcodes, + nama sheet yang sedang dibaca."""
    wb = _open(path)
    try:
        for ws in wb.worksheets:
            if not ws.title.upper().startswith("DATA"):
                continue
            rows = ws.iter_rows(values_only=True)
            header = [text(h).lower() for h in next(rows, ())]
            if not REQUIRED <= set(header):
                continue
            category = ws.title[4:].strip()   # "DATA GOODSOLE (RETURN)" → "GOODSOLE (RETURN)"
            col = {name: i for i, name in enumerate(header) if name}
            for r in rows:
                get = lambda name: r[col[name]] if name in col and col[name] < len(r) else None   # noqa: E731
                model = text(get("model"))
                if not model:   # baris judul kategori ("IP", "PHYLON", …) & baris kosong
                    continue
                barcode = text(get("barcode riil"))
                yield ws.title, (kind, category, text(get("production")), model, text(get("color")),
                                 text(get("label size")), number(get("label quantity")),
                                 text(get("item")) or None, text(get("paint")) or None,
                                 "" if barcode in BAD_BARCODES else barcode)
    finally:
        wb.close()


STAGE_SQL = """
CREATE TABLE prod  (name TEXT PRIMARY KEY, code TEXT);
CREATE TABLE model (name TEXT PRIMARY KEY, code TEXT, long_name TEXT);
CREATE TABLE color (name TEXT PRIMARY KEY, code TEXT, long_name TEXT);
CREATE TABLE size  (label TEXT PRIMARY KEY, code_genap TEXT, code_pecahan TEXT, sort INTEGER);
CREATE TABLE rows  (kind TEXT, category TEXT, production TEXT, model TEXT, color TEXT, size TEXT,
                    qty INTEGER, item TEXT, paint TEXT, barcode TEXT);
"""


def stage(files: dict[str, Path], stage_path: Path, progress: Optional[Progress] = None) -> dict:
    """files = {"G": path, "P": path} (boleh salah satu). Hasil ke database sementara stage_path."""
    progress = progress or (lambda msg, n: None)
    stage_path.unlink(missing_ok=True)
    kinds = [k for k in ("G", "P") if k in files]   # GENAP dulu: kodenya diutamakan

    lists = {}
    for k in kinds:
        progress(f"Membaca sheet LIST {KIND_NAME[k]}…", 0)
        lists[k] = read_list(files[k])
    merged = {"prod": {}, "model": {}, "color": {}}
    conflicts = 0
    for k in kinds:
        for key in merged:
            for name, val in lists[k][key].items():
                if name not in merged[key]:
                    merged[key][name] = val
                elif merged[key][name] != val and (key == "prod" or merged[key][name][0] != val[0]):
                    conflicts += 1   # kode beda antara LIST GENAP & PECAHAN → versi GENAP dipakai
    sizes: dict[str, list] = {}   # label → [code_genap, code_pecahan, urutan]
    for k in kinds:
        for label, code in lists[k]["size"].items():
            sizes.setdefault(label, [None, None, len(sizes)])[0 if k == "G" else 1] = code

    total = 0
    with closing(sqlite3.connect(stage_path)) as st:
        st.executescript(STAGE_SQL)
        st.executemany("INSERT INTO prod VALUES (?, ?)", merged["prod"].items())
        st.executemany("INSERT INTO model VALUES (?, ?, ?)", [(n, c, ln) for n, (c, ln) in merged["model"].items()])
        st.executemany("INSERT INTO color VALUES (?, ?, ?)", [(n, c, ln) for n, (c, ln) in merged["color"].items()])
        st.executemany("INSERT INTO size VALUES (?, ?, ?, ?)", [(lb, g, p, i) for lb, (g, p, i) in sizes.items()])
        for k in kinds:
            batch, sheet = [], ""
            for sheet, row in read_data(files[k], k):
                batch.append(row)
                if len(batch) >= BATCH:
                    st.executemany("INSERT INTO rows VALUES (?,?,?,?,?,?,?,?,?,?)", batch)
                    total += len(batch)
                    batch.clear()
                    progress(f"Membaca {KIND_NAME[k]} · {sheet}", total)
            st.executemany("INSERT INTO rows VALUES (?,?,?,?,?,?,?,?,?,?)", batch)
            total += len(batch)
            progress(f"Membaca {KIND_NAME[k]} · {sheet}", total)
        st.commit()
        counts = {k: st.execute("SELECT COUNT(*) FROM rows WHERE kind = ?", (k,)).fetchone()[0] for k in kinds}
        empty = {k: n for k, n in counts.items() if n == 0}
    if empty:
        raise ExcelError(f"File {', '.join(KIND_NAME[k] for k in empty)} tidak berisi baris data")
    return {"rows": counts, "listConflicts": conflicts}


# ---------- 3. Tukar ke database utama ----------

def backup_db() -> Optional[Path]:
    """Salin database utama ke data/backups/ (sqlite backup API: aman walau sedang dipakai)."""
    if not DB_PATH.exists():
        return None
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    dst = BACKUP_DIR / f"label-{datetime.now():%Y%m%d-%H%M%S}-sebelum-import-excel.db"
    with closing(sqlite3.connect(DB_PATH, timeout=60)) as src, closing(sqlite3.connect(dst)) as out:
        src.backup(out)
    for old in sorted(BACKUP_DIR.glob("label-*-sebelum-import-excel.db"))[:-KEEP_IMPORT_BACKUPS]:
        old.unlink(missing_ok=True)
    return dst


def _changes(conn, table: str, key: str, cols: list[str]) -> tuple[int, int]:
    """(baru, berubah) antara st.<tabel sementara> dan main.<tabel>."""
    stage_table = {"productions": "prod", "models": "model", "colors": "color", "sizes": "size"}[table]
    new = conn.execute(f"SELECT COUNT(*) FROM st.{stage_table} s WHERE NOT EXISTS "
                       f"(SELECT 1 FROM main.{table} m WHERE m.{key} = s.{key})").fetchone()[0]
    diff = " OR ".join(f"(s.{c} IS NOT NULL AND s.{c} IS NOT m.{c})" for c in cols)
    changed = conn.execute(f"SELECT COUNT(*) FROM st.{stage_table} s JOIN main.{table} m "
                           f"ON m.{key} = s.{key} WHERE {diff}").fetchone()[0]
    return new, changed


def apply(stage_path: Path, kinds: list[str]) -> dict:
    """Ganti baris data jenis `kinds` dengan isi database sementara. Satu transaksi: gagal = tidak ada yang berubah."""
    backup = backup_db()
    stamp = now_iso()
    marks = ", ".join("?" * len(kinds))
    # isolation_level=None: BEGIN/COMMIT ditulis sendiri; timeout: tunggu kalau ada yang sedang menulis
    with closing(sqlite3.connect(DB_PATH, timeout=60, isolation_level=None)) as conn:
        conn.execute("ATTACH DATABASE ? AS st", (str(stage_path),))
        conn.execute("BEGIN IMMEDIATE")
        try:
            codes = {
                "productions": _changes(conn, "productions", "name", ["code"]),
                "models": _changes(conn, "models", "name", ["code", "long_name"]),
                "colors": _changes(conn, "colors", "name", ["code", "long_name"]),
                "sizes": _changes(conn, "sizes", "label", ["code_genap", "code_pecahan"]),
            }
            # "WHERE true" wajib di SQLite untuk INSERT … SELECT … ON CONFLICT
            conn.execute("""INSERT INTO main.productions (name, code) SELECT name, code FROM st.prod WHERE true
                            ON CONFLICT(name) DO UPDATE SET code = excluded.code""")
            for table, src in (("models", "model"), ("colors", "color")):
                conn.execute(f"""INSERT INTO main.{table} (name, code, long_name)
                                 SELECT name, code, long_name FROM st.{src} WHERE true
                                 ON CONFLICT(name) DO UPDATE SET code = excluded.code,
                                   long_name = coalesce(excluded.long_name, {table}.long_name)""")
            conn.execute("""INSERT INTO main.sizes (label, code_genap, code_pecahan, sort)
                            SELECT label, code_genap, code_pecahan,
                                   (SELECT coalesce(max(sort), 0) FROM main.sizes) + 1 + sort FROM st.size WHERE true
                            ON CONFLICT(label) DO UPDATE SET
                              code_genap = coalesce(excluded.code_genap, sizes.code_genap),
                              code_pecahan = coalesce(excluded.code_pecahan, sizes.code_pecahan)""")
            deleted = conn.execute(f"DELETE FROM main.barcodes WHERE kind IN ({marks})", kinds).rowcount
            conn.execute("""INSERT INTO main.barcodes (kind, category, production, model, color, size, qty, item,
                                                       paint, barcode, created_at, created_by)
                            SELECT kind, category, production, model, color, size, qty, item, paint, barcode,
                                   ?, 'import' FROM st.rows ORDER BY rowid""", (stamp,))
            per_cat = conn.execute("SELECT kind, category, COUNT(*) FROM st.rows GROUP BY kind, category "
                                   "ORDER BY MIN(rowid)").fetchall()
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.execute("DETACH DATABASE st")
    return {
        "backup": backup.name if backup else None,
        "deleted": deleted,
        "categories": [{"kind": k, "name": c, "rows": n} for k, c, n in per_cat],
        "codes": {t: {"new": n, "changed": ch} for t, (n, ch) in codes.items()},
    }


def import_files(files: dict[str, Path], stage_path: Path, progress: Optional[Progress] = None) -> dict:
    """Langkah 2 + 3 sekaligus (dipakai import_excel.py & api_import.py)."""
    try:
        staged = stage(files, stage_path, progress)
        (progress or (lambda m, n: None))("Menyimpan ke database…", sum(staged["rows"].values()))
        result = apply(stage_path, [k for k in ("G", "P") if k in files])
        return {**result, "rows": staged["rows"], "listConflicts": staged["listConflicts"]}
    finally:
        stage_path.unlink(missing_ok=True)
