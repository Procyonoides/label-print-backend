"""Baca desain ZebraDesigner 2 (.lbl) → objek sederhana dalam mm, untuk dijadikan template Designer.

Format .lbl tidak didokumentasikan (dibongkar sendiri, 2026-12-19, dari 664 file asli user):
- File OLE (seperti .doc lama). Desainnya di stream "Contents", diawali b"\\n\\x00NicePower\\x00".
- Ukuran label: int32 lebar & tinggi di offset 31 & 35, satuan 0,01 mm.
- Tiap objek = record:
    u32 jenis | int32 kiri, atas, kanan, bawah (0,01 mm, kotak luar setelah diputar) |
    double x, y, lebar, tinggi (cm) | u32 ? | u32 rotasi | u16 ? | u16 nomor objek | data khusus jenis
  Record dikenali dari cirinya: angka int32 = angka double × 1000 (cm), atau × 2540 kalau satuan
  desainnya inci; (x, y) = titik patokan, bisa pojok / tengah sisi / tengah. Di antara record kadang ada
  byte lain, jadi file dipindai byte per byte (gambar dilewati utuh supaya cepat).
- Jenis: 0x12d teks, 0x12e kotak, 0x12f gambar, 0x130 barcode, 0x131 garis.
  Teks   : u16 panjang (+ nol) | isi (cp1252, baris dipisah \\r\\n) | int16 tinggi huruf (0,1 mm, negatif)
           | int16 lebar rata-rata | ... | u32 weight | ... | nama font (mis. "ZEBRA 0" = font printer ^A0)
  Kotak  : u32 tebal garis (0,01 mm) | u32 (selalu sama) | 2 double
  Garis  : selalu lurus mendatar/tegak; kotak luarnya = garisnya (tebal = sisi pendek)
  Gambar : ... | u32 ukuran | BITMAPINFOHEADER + piksel (semua file user: 24 bit)
- u32 jenis: 16 bit bawah = jenis, 16 bit atas = tanda (1 = objek keluar label, merah di ZebraDesigner;
  sebagian keluar → tetap diimport, seluruhnya di luar → dilewati + dilaporkan).
- Rotasi: 0–3 = kelipatan 90° (lawan arah jarum jam: 1 = teks dibaca dari bawah ke atas),
  atau langsung derajat (90/180/270) di file yang lebih baru. Hanya 16 bit bawah yang dipakai.
Yang belum didukung (dilewati + dilaporkan): barcode & jenis lain.
"""

import base64
import io
import struct
import zlib

import olefile

TEXT, BOX, IMAGE, BARCODE, LINE = 0x12D, 0x12E, 0x12F, 0x130, 0x131
NAMES = {BARCODE: "barcode"}
MAGIC = b"\n\x00NicePower\x00"
PX_PER_MM = 16          # gambar diperkecil sampai ±16 piksel/mm (printer 8 titik/mm, jadi tetap tajam)


class LblError(ValueError):
    """File tidak bisa dibaca; pesannya untuk ditampilkan ke pengguna."""


def _mm(v: int) -> float:
    return round(v / 100, 2)


def _record_at(c: bytes, i: int):
    """Record objek di posisi i? → (jenis, kiri, atas, kanan, bawah) dalam 0,01 mm, atau None."""
    t, flag = struct.unpack_from("<HH", c, i)
    # 16 bit atas = tanda: 1 = objek (sebagian) keluar label (di ZebraDesigner digambar merah)
    if not 0x120 <= t <= 0x140 or flag > 1:
        return None
    l, tp, r, b = struct.unpack_from("<4i", c, i + 4)
    if not (-100000 < l <= r < 200000 and -100000 < tp <= b < 200000):
        return None
    x, y, w, h = struct.unpack_from("<4d", c, i + 20)
    # double dalam cm (× 1000 = 0,01 mm) atau, kalau satuan desainnya inci, dalam inci (× 2540)
    for k in (1000, 2540):
        if abs(w * k - (r - l)) > 3 or abs(h * k - (b - tp)) > 3:
            continue
        # titik patokan (x, y) = salah satu dari 9 titik kotak luar (pojok, tengah sisi, tengah),
        # sesuai "anchor" di ZebraDesigner (teks yang diputar: patokannya ikut berputar)
        if min(abs(x * k - v) for v in (l, (l + r) / 2, r)) > 3:
            continue
        if min(abs(y * k - v) for v in (tp, (tp + b) / 2, b)) > 3:
            continue
        return t, l, tp, r, b
    return None


def _rotation(c: bytes, i: int) -> int:
    v = struct.unpack_from("<I", c, i + 56)[0] & 0xFFFF
    return (v * 90 if v <= 3 else v) % 360


def _png(width: int, height: int, gray: bytes) -> str:
    """Piksel abu-abu 8 bit → PNG data URL (encoder kecil, tanpa Pillow)."""
    raw = b"".join(b"\x00" + gray[y * width:(y + 1) * width] for y in range(height))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw, 9))
           + chunk(b"IEND", b""))
    return "data:image/png;base64," + base64.b64encode(png).decode()


def _image(dib: bytes, w_mm: float, h_mm: float, rotation: int) -> str:
    """DIB (BITMAPINFOHEADER + piksel) → PNG abu-abu, diperkecil & diputar seperti di desain."""
    hsz, width, height, _planes, bpp, comp = struct.unpack_from("<IiiHHI", dib, 0)
    if comp not in (0, 3) or bpp not in (1, 4, 8, 24, 32) or width <= 0 or height == 0:
        raise LblError(f"format gambar tidak dikenal ({bpp} bit, kompresi {comp})")
    top_down = height < 0
    height = abs(height)
    ncolors = struct.unpack_from("<I", dib, 32)[0] or (1 << bpp if bpp <= 8 else 0)
    pal_at = hsz + (12 if comp == 3 and hsz == 40 else 0)
    palette = [dib[pal_at + k * 4: pal_at + k * 4 + 3] for k in range(ncolors)]
    pix_at = pal_at + ncolors * 4
    stride = ((width * bpp + 31) // 32) * 4
    if pix_at + stride * height > len(dib):
        raise LblError("data gambar terpotong")

    # sisi gambar searah sisi kotak di label (gambar diputar 90/270 → sisi tertukar)
    across_w, across_h = (h_mm, w_mm) if rotation in (90, 270) else (w_mm, h_mm)
    step = max(1, int(min(width / max(across_w * PX_PER_MM, 1), height / max(across_h * PX_PER_MM, 1))))
    xs = range(0, width, step)
    ys = range(0, height, step)

    def lum(bgr: bytes) -> int:
        return (bgr[2] * 299 + bgr[1] * 587 + bgr[0] * 114) // 1000

    gray_pal = [lum(p) if len(p) == 3 else 255 for p in palette]
    rows = []
    for y in ys:
        src_y = y if top_down else height - 1 - y
        row = dib[pix_at + src_y * stride: pix_at + (src_y + 1) * stride]
        if bpp in (24, 32):
            n = bpp // 8
            rows.append(bytes(lum(row[x * n: x * n + 3]) for x in xs))
        elif bpp == 8:
            rows.append(bytes(gray_pal[row[x]] if row[x] < len(gray_pal) else 255 for x in xs))
        else:
            per = 8 // bpp
            mask = (1 << bpp) - 1
            out = []
            for x in xs:
                k = (row[x // per] >> ((per - 1 - x % per) * bpp)) & mask
                out.append(gray_pal[k] if k < len(gray_pal) else 255)
            rows.append(bytes(out))
    w, h = len(xs), len(ys)

    # putar lawan arah jarum jam (sama dengan arah rotasi teks)
    if rotation == 180:
        rows = [r[::-1] for r in rows[::-1]]
    elif rotation == 90:   # kolom kanan jadi baris atas
        rows = [bytes(rows[y][x] for y in range(h)) for x in range(w - 1, -1, -1)]
        w, h = h, w
    elif rotation == 270:  # kolom kiri jadi baris atas, dibaca dari bawah
        rows = [bytes(rows[y][x] for y in range(h - 1, -1, -1)) for x in range(w)]
        w, h = h, w
    return _png(w, h, b"".join(rows))


def _text(c: bytes, i: int) -> dict:
    n = struct.unpack_from("<H", c, i + 64)[0]
    if not 1 <= n <= 2000:
        raise LblError("teks rusak")
    text = c[i + 66: i + 65 + n].decode("cp1252", "replace")
    p = i + 66 + n
    height = abs(struct.unpack_from("<h", c, p)[0])
    weight = struct.unpack_from("<I", c, p + 8)[0]
    font = c[p + 18: p + 60].split(b"\x00")[0].decode("cp1252", "replace")
    return {"text": text, "fontMm": round(height / 10, 2), "bold": weight >= 600, "font": font}


def read_lbl(data: bytes) -> dict:
    if not olefile.isOleFile(io.BytesIO(data)):
        raise LblError("Bukan file ZebraDesigner (.lbl)")
    ole = olefile.OleFileIO(io.BytesIO(data))
    if not ole.exists("Contents"):
        raise LblError("Bukan file ZebraDesigner (.lbl): isi desain tidak ditemukan")
    c = ole.openstream("Contents").read()
    if not c.startswith(MAGIC) or len(c) < 200:
        raise LblError("Format .lbl ini belum dikenal (bukan ZebraDesigner 2)")
    width, height = struct.unpack_from("<ii", c, 31)
    if not (500 <= width <= 50000 and 500 <= height <= 50000):
        raise LblError("Ukuran label di file tidak masuk akal")

    objects: list[dict] = []
    skipped: dict[str, int] = {}
    i, end = 0, len(c) - 72
    while i < end:
        rec = _record_at(c, i)
        if not rec:
            i += 1
            continue
        t, l, tp, r, b = rec
        box = {"x": _mm(l), "y": _mm(tp), "w": _mm(r - l), "h": _mm(b - tp)}
        nxt = i + 52
        if r <= 0 or b <= 0 or l >= width or tp >= height:
            # seluruhnya di luar label (objek "diparkir", tidak ikut tercetak di ZebraDesigner)
            skipped["objek di luar label"] = skipped.get("objek di luar label", 0) + 1
            if t == IMAGE:   # lewati data gambarnya utuh
                j = c.find(b"\x28\x00\x00\x00", i + 52, i + 200)
                size = struct.unpack_from("<I", c, j - 4)[0] if j > 0 else 0
                nxt = j + size if j > 0 and 40 < size <= len(c) - j else nxt
            i = nxt
            continue
        if t == TEXT:
            objects.append({"kind": "text", **box, "rotation": _rotation(c, i), **_text(c, i)})
        elif t == BOX:
            thick = struct.unpack_from("<I", c, i + 64)[0]
            objects.append({"kind": "box", **box, "thickness": _mm(thick)})
        elif t == LINE:
            objects.append({"kind": "line", **box})
        elif t == IMAGE:
            j = c.find(b"\x28\x00\x00\x00", i + 52, i + 200)   # awal BITMAPINFOHEADER
            size = struct.unpack_from("<I", c, j - 4)[0] if j > 0 else 0
            if j < 0 or not 40 < size <= len(c) - j:
                raise LblError("Gambar di file rusak")
            try:
                src = _image(c[j: j + size], box["w"], box["h"], _rotation(c, i))
                objects.append({"kind": "image", **box, "src": src})
            except LblError:
                skipped["gambar"] = skipped.get("gambar", 0) + 1
            nxt = j + size
        else:
            name = NAMES.get(t, f"objek {t:#x}")
            skipped[name] = skipped.get(name, 0) + 1
        i = nxt
    return {"widthMm": _mm(width), "heightMm": _mm(height), "objects": objects, "skipped": skipped}
