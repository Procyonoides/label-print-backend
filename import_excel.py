"""import_excel.py — import Excel TEMPLATE BARCODE GENAP & PECAHAN lewat terminal.

Biasanya cukup lewat aplikasi: halaman Data → tombol "Import Excel" (semua pengguna).
Script ini untuk jaga-jaga (mis. database baru di server lain).

Pakai (venv aktif, di folder label-print-backend):
    python import_excel.py                          # file default di ../template-excel/
    python import_excel.py --genap A.xlsx           # hanya GENAP (baris pecahan tidak disentuh)
    python import_excel.py --genap A.xlsx --pecahan B.xlsx

Baris data jenis file itu DIGANTI isi Excel, kode dari sheet LIST ditambah/diperbarui, database
lama di-backup otomatis ke data/backups/. Detail: excel_import.py.
Jangan dijalankan bersamaan dengan import dari aplikasi.
"""
import argparse
import time
from pathlib import Path

from db import DB_PATH, init_db
from excel_import import KIND_NAME, check_file, import_files

EXCEL_DIR = Path(__file__).parent.parent / "template-excel"
DEFAULT_GENAP = EXCEL_DIR / "TEMPLATE BARCODE GENAP RBG.xlsx"
DEFAULT_PECAHAN = EXCEL_DIR / "TEMPLATE BARCODE PECAHAN RBG.xlsx"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--genap", type=Path)
    ap.add_argument("--pecahan", type=Path)
    args = ap.parse_args()
    if not args.genap and not args.pecahan:
        args.genap, args.pecahan = DEFAULT_GENAP, DEFAULT_PECAHAN
    t0 = time.time()
    print(f"Database : {DB_PATH}")
    init_db()

    files = {}
    for path in (args.genap, args.pecahan):
        if path:
            info = check_file(path)
            print(f"{path.name}: {KIND_NAME[info['kind']]}, {len(info['categories'])} sheet DATA")
            files[info["kind"]] = path
    stage_path = DB_PATH.parent / "import-tmp" / "stage-terminal.db"
    stage_path.parent.mkdir(parents=True, exist_ok=True)

    last = [0.0]

    def progress(msg: str, n: int):
        if time.time() - last[0] > 2:   # cetak paling sering tiap 2 detik
            last[0] = time.time()
            print(f"  {msg} ({n:,} baris)")

    r = import_files(files, stage_path, progress)
    print("\n================ HASIL IMPORT ================")
    print(f"Backup   : {r['backup']}")
    for k, n in r["rows"].items():
        print(f"{KIND_NAME[k]:<8} : {n:,} baris")
    for c in r["categories"]:
        print(f"   {KIND_NAME[c['kind']]:<8} {c['name']:<20} {c['rows']:>8,}")
    for table, ch in r["codes"].items():
        print(f"{table:<12}: {ch['new']} baru, {ch['changed']} berubah")
    if r["listConflicts"]:
        print(f"Kode beda antara LIST GENAP & PECAHAN: {r['listConflicts']} (dipakai versi GENAP)")
    print(f"\nSelesai dalam {time.time() - t0:.0f} detik")


if __name__ == "__main__":
    main()
