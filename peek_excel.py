# peek_excel.py — lihat struktur Excel: nama sheet, header, jumlah baris, contoh data
# Pakai: python peek_excel.py "data/TEMPLATE BARCODE GENAP RBG.xlsx"
import sys
from openpyxl import load_workbook

FILE = sys.argv[1] if len(sys.argv) > 1 else "data/TEMPLATE BARCODE GENAP RBG.xlsx"

wb = load_workbook(FILE, read_only=True, data_only=True)

for ws in wb.worksheets:
    rows = ws.iter_rows(values_only=True)
    header = next(rows, None)
    samples = []
    count = 0
    for row in rows:
        if any(c is not None for c in row):   # lewati baris kosong
            count += 1
            if len(samples) < 2:
                samples.append(row)
    print(f"=== {ws.title} ({count} baris data)")
    print("header :", header)
    for s in samples:
        print("contoh :", s)
    print()
