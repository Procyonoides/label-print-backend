"""label_ruler.py — tes cetak "penggaris" untuk mengukur posisi label di kertas.

Satu baris kertas (^PW832 ^LL600, sama dengan label QC & Designer) berisi:
  - penggaris TEGAK di tengah tiap kolom label: garis tiap 1 mm sepanjang 0..75 mm (titik y 0..600),
    garis lebih panjang tiap 5 mm, angka tiap 5 mm;
  - penggaris DATAR melintang seluruh kertas: garis tiap 1 mm sepanjang 0..104 mm (titik x 0..832),
    angka tiap 10 mm.
Garis yang jatuh di celah antar label tidak menempel di liner, jadi tepi label terbaca dari garis
pertama/terakhir yang tercetak. Angka = posisi dalam mm dari pojok kiri atas halaman printer
(1 mm = 8 titik di 203 dpi). Hasilnya dipakai untuk mengatur COL_X / LABEL_TOP.
"""
from label_qc import COL_X, printer_settings

DOT = 8                      # titik per mm
PAGE_W, PAGE_H = 832, 600    # sama dengan label QC & Designer
HRULER_Y = 160               # posisi penggaris datar (titik dari atas), di luar angka penggaris tegak


def tick_len(k: int) -> int:
    return 64 if k % 10 == 0 else 40 if k % 5 == 0 else 20


def ruler_zpl(method=None) -> str:
    before, inside = printer_settings(None, None, method)
    z = [before, f"^XA^CI28^PW{PAGE_W}^LL{PAGE_H}^LH0,0{inside}"]
    centers = [c + 200 for c in COL_X]
    # penggaris tegak di tengah tiap kolom
    for cx in centers:
        z.append(f"^FO{cx},0^GB2,{PAGE_H},2^FS")                    # garis tengah
        for k in range(0, PAGE_H // DOT + 1):
            y = min(k * DOT, PAGE_H - 2)
            n = tick_len(k)
            z.append(f"^FO{cx - n},{y}^GB{n},2,2^FS")               # garis ukur ke kiri
            if k % 5 == 0:
                z.append(f"^FO{cx + 8},{max(0, y - 10)}^A0N,22,18^FD{k}^FS")
    # penggaris datar melintang kertas
    z.append(f"^FO0,{HRULER_Y}^GB{PAGE_W},2,2^FS")
    for k in range(0, PAGE_W // DOT + 1):
        x = min(k * DOT, PAGE_W - 2)
        n = tick_len(k)
        if any(cx + 4 <= x <= cx + 50 for cx in centers):
            continue        # jangan menimpa angka penggaris tegak (penggaris datar dibaca di tepi label)
        z.append(f"^FO{x},{HRULER_Y - n}^GB2,{n},2^FS")             # garis ukur ke atas
        # angka tiap 10 mm, kecuali yang akan menimpa angka penggaris tegak
        if k % 10 == 0 and not any(cx - 40 < x < cx + 60 for cx in centers):
            z.append(f"^FO{max(0, x - 10)},{HRULER_Y + 8}^A0N,22,18^FD{k}^FS")
    z.append("^PQ1^XZ")
    return "".join(z)
