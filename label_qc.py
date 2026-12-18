# label_qc.py — layout label QC PASS
# Desain ditulis "landscape" seperti di ZebraDesigner: lebar 70 mm x tinggi 50 mm.
# Label fisiknya portrait (±50 x 70 mm, 2 kolom, jarak antar baris 75 mm),
# jadi semua elemen diputar 90°.

DOTS_PER_MM = 8              # ZT411 203 dpi
LABEL_W = 70 * DOTS_PER_MM   # 560 dots, lebar desain (landscape) = tinggi fisik label
LABEL_H = 50 * DOTS_PER_MM   # 400 dots, tinggi desain = lebar fisik label

# --- Kalibrasi (dari tes print KIRI/KANAN di kertas asli) ---
COL_X = [6, 428]             # tepi kiri label kolom kiri & kanan (dots)
Y_OFF = 20                   # geser ke bawah supaya tidak jatuh di celah atas label
ROTATE = "R"                 # "R" = putar 90°, "B" = putar 270°. Ganti kalau hasil cetak terbalik.


def to_phys(col, u, v, w, h):
    """Ubah kotak di desain (u, v, lebar w, tinggi h) jadi posisi fisik (x, y) di kertas."""
    if ROTATE == "R":
        x, y = LABEL_H - v - h, u
    else:
        x, y = v, LABEL_W - u - w
    return COL_X[col] + x, Y_OFF + y


def clean(s):
    """Buang karakter ^ dan ~ karena itu perintah ZPL."""
    return str(s).replace("^", "").replace("~", "")


def fit_width(s, max_w, h):
    """Lebar huruf; dikecilkan otomatis kalau teks terlalu panjang."""
    fw = int(h * 0.8)
    if len(s) * fw * 0.55 > max_w:
        fw = int(max_w / (len(s) * 0.55))
    return max(fw, 10)


def box(col, u, v, w, h, t=3):
    """Kotak / garis. Lebar & tinggi ditukar karena diputar."""
    x, y = to_phys(col, u, v, w, h)
    return f"^FO{x},{y}^GB{h},{w},{t}^FS"


def text(col, u, v, w, h, s, align="L"):
    """Teks satu baris di area selebar w, tinggi huruf h. align: L / C / R."""
    s = clean(s)
    x, y = to_phys(col, u, v, w, h)
    return f"^FO{x},{y}^A0{ROTATE},{h},{fit_width(s, w, h)}^FB{w},1,0,{align}^FD{s}^FS"


def vertical_text(col, u, v, w, h, s):
    """Teks tegak (dibaca dari bawah ke atas di desain), contoh: QC PASS."""
    orient = "N" if ROTATE == "R" else "I"
    x, y = to_phys(col, u, v, w, h)
    return f"^FO{x},{y}^A0{orient},{w},{int(w * 1.4)}^FB{h},1,0,C^FD{clean(s)}^FS"


def barcode(col, u, v, w, h, data):
    """Barcode Code 128 di tengah area selebar w, tinggi batang h."""
    data = clean(data)
    bw = (11 * (len(data) + 2) + 13) * 2   # perkiraan lebar Code 128 (module 2 dots)
    u0 = u + max(0, (w - bw) // 2)
    x, y = to_phys(col, u0, v, bw, h)
    return f"^FO{x},{y}^BY2^BC{ROTATE},{h},N,N,N^FD{data}^FS"


def qc_label(col, d):
    """Satu label QC PASS di kolom col (0 = kiri, 1 = kanan). d = data label."""
    L, R, T, B = 10, 550, 16, 384   # tepi kotak luar
    SEP = 486                       # garis sebelum strip QC PASS
    LBL = 100                       # garis setelah kolom judul (MODEL, COLOR, ...)
    MID = 245                       # garis PRD | ITEM
    QX = 335                        # garis ITEM | nilai, dan DATE/SHIFT | QTY
    z = [
        box(col, L, T, R - L, B - T, 4),     # kotak luar
        box(col, SEP, T, 3, B - T),          # garis strip QC PASS
        box(col, LBL, T, 3, 318 - T),        # garis kolom judul
        box(col, MID, 170, 3, 38),           # PRD | ITEM
        box(col, QX, 170, 3, 148),           # ITEM | nilai, DATE/SHIFT | QTY
        box(col, L, 282, QX - L, 3),         # DATE | SHIFT
        box(col, QX, 247, SEP - QX, 3),      # Q T Y | angka
    ]
    for v in [74, 122, 170, 208, 318]:      # garis horizontal antar baris
        z.append(box(col, L, v, SEP - L, 3))

    z += [
        text(col, 14, 24, 82, 40, "MODEL"),
        text(col, 14, 80, 82, 36, "COLOR"),
        text(col, 14, 128, 82, 36, "SIZE"),
        text(col, 14, 176, 82, 30, "PRD"),
        text(col, MID + 6, 176, 82, 30, "ITEM"),
        text(col, 14, 228, 82, 40, "DATE"),
        text(col, 14, 288, 82, 28, "SHIFT"),
        text(col, QX + 4, 212, SEP - QX - 8, 32, "Q T Y", "C"),

        text(col, LBL + 6, 22, SEP - LBL - 12, 48, d["model"]),
        text(col, LBL + 6, 78, SEP - LBL - 12, 40, d["color"]),
        text(col, LBL + 6, 127, SEP - LBL - 12, 40, d["size"]),
        text(col, LBL + 6, 176, MID - LBL - 10, 30, d["prd"]),
        text(col, QX + 5, 176, SEP - QX - 10, 30, d["item"]),
        text(col, QX + 4, 256, SEP - QX - 8, 56, d["qty"], "C"),

        barcode(col, L, 324, SEP - L, 36, d["barcode"]),
        text(col, L, 361, SEP - L, 18, d["barcode"], "C"),

        vertical_text(col, SEP + 6, T + 8, 52, B - T - 16, "QC PASS"),
    ]
    return z


SPEED_RANGE = (2, 14)      # ZT411 203 dpi: 2–14 inci/detik
DARKNESS_RANGE = (0, 30)   # ~SD 00–30


def printer_settings(speed=None, darkness=None, method=None):
    """Perintah speed, darkness & metode cetak (None = ikuti pengaturan printer, tidak dikirim apa-apa).

    ~SD = darkness 0–30 (perintah tilde, ditaruh sebelum ^XA).
    ^PR = speed cetak dalam inci/detik (di dalam format ^XA…^XZ).
    ^MT = metode cetak: T = thermal transfer (pakai ribbon), D = direct thermal (tanpa ribbon).
    Keduanya tetap berlaku di printer sampai diganti job lain (tidak tersimpan permanen
    setelah printer dimatikan, karena tidak dikirim ^JUS).
    """
    before = f"~SD{int(darkness):02d}" if darkness is not None else ""
    inside = f"^PR{int(speed)}" if speed is not None else ""
    if method in ("T", "D"):
        inside += f"^MT{method}"
    return before, inside


def build_zpl(labels, speed=None, darkness=None, method=None):
    """labels = list data label. Dicetak 2 per baris (kiri, kanan); ganjil → kanan kosong."""
    before, inside = printer_settings(speed, darkness, method)
    out = [before]
    for i in range(0, len(labels), 2):
        z = ["^XA^CI28^PW832^LL600^LH0,0" + inside]
        for col, d in enumerate(labels[i:i + 2]):
            z += qc_label(col, d)
        z.append("^XZ")
        out.append("".join(z))
    return "".join(out)
