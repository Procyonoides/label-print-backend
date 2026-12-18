"""label_template.py — label custom dari Designer → ZPL.

Gambar label (teks, kotak, elips, gambar…) sudah dibuat browser sebagai bitmap 1 bit (lib/labelRaster.ts).
Satu "job" = satu gambar label + daftar barcode-nya. Di sini hanya disusun ZPL-nya:
  ~DG  simpan tiap gambar SEKALI di memori printer (R:), dikompres (ASCII compression ZPL),
  ^XG  panggil gambar itu di kolom kiri / kanan tiap baris kertas,
  ^BC  barcode dicetak dengan perintah printer (tajam, pasti terbaca scanner),
  ^PQ  baris kertas yang sama berturut-turut dicetak sekali perintah, lalu semua gambar dihapus (^ID).

Print dari Designer = 1 job dengan copies N. Print dari halaman Print = banyak job (satu per baris data,
isinya beda-beda), masing-masing dengan copies sendiri; urutan label = urutan job, 2 label per baris kertas.

Kertas sama dengan label QC PASS: 2 kolom per baris (COL_X = tepi kiri tiap label).
Template diletakkan di TENGAH label fisik: template seukuran label (50 × 74 mm) mengisi label penuh,
template yang lebih kecil diberi jarak sama di kiri-kanan & atas-bawah.
"""
import re

from label_qc import COL_X, printer_settings

PAGE_W, PAGE_H = 832, 600          # satu baris kertas (dots), sama dengan ^PW / ^LL label QC
MAX_W, MAX_H = 400, 592            # label fisik 50 × 74 mm (koreksi user 2026-12-17: 70 mm kurang 4 mm)
LABEL_TOP = 8                      # perkiraan tepi atas label di kertas (tes print: garis y=8 jatuh di celah);
                                   # 8 + 592 = 600 = ^LL, jadi label setinggi 74 mm pas sampai bawah halaman
GRAPHIC_PREFIX = "R:LD"            # gambar sementara di memori printer: R:LD0001.GRF, R:LD0002.GRF, …
BARCODE_SAFE = re.compile(r"^[\x20-\x7E]+$")   # Code 128 B: huruf/angka/simbol ASCII biasa
HEX_RE = re.compile(r"[0-9A-F]*")


def clean_data(s: str) -> str:
    """Buang karakter ^ dan ~ (perintah ZPL)."""
    return s.replace("^", "").replace("~", "")


def graphic_name(i: int) -> str:
    return f"{GRAPHIC_PREFIX}{i + 1:04d}.GRF"


# ---------- Kompresi gambar (ZPL "Alternative Data Compression Scheme for ~DG") ----------
# Huruf di depan karakter hex = jumlah ulang: G..Y = 1..19, g..z = 20..400 (kelipatan 20), dijumlahkan.
# ","  = sisa baris diisi 0 (putih), "!" = sisa baris diisi F (hitam), ":" = ulangi baris sebelumnya.
# Label kebanyakan putih & banyak baris kembar → biasanya 5–15× lebih kecil dari hex biasa.

def _repeat(n: int) -> str:
    """Huruf jumlah ulang untuk 2..419 (dipanggil _runs, yang memecah run lebih panjang)."""
    out = []
    hi, lo = divmod(n, 20)
    if hi:
        out.append(chr(ord("f") + hi))   # g = 20 … z = 400
    if lo:
        out.append(chr(ord("F") + lo))   # G = 1 … Y = 19
    return "".join(out)


def _runs(s: str) -> str:
    out = []
    i = 0
    while i < len(s):
        j = i
        while j < len(s) and s[j] == s[i]:
            j += 1
        n = j - i
        while n > 0:
            part = min(n, 419)               # satu token maks 400 + 19
            out.append(s[i] if part == 1 else _repeat(part) + s[i])
            n -= part
        i = j
    return "".join(out)


def acs_compress(hex_str: str, bytes_per_row: int) -> str:
    """Hex gambar (baris demi baris) → hex terkompres ZPL."""
    w = bytes_per_row * 2
    out = []
    prev = None
    for i in range(0, len(hex_str), w):
        row = hex_str[i:i + w]
        if row == prev:
            out.append(":")
            continue
        prev = row
        body, tail = row.rstrip("0"), ","
        if len(body) == len(row):                    # tidak berakhir putih → coba berakhir hitam
            body, tail = row.rstrip("F"), "!"
            if len(body) == len(row):
                tail = ""
        out.append(_runs(body) + tail)
    return "".join(out)


def acs_decompress(data: str, bytes_per_row: int) -> str:
    """Kebalikan acs_compress (untuk tes): hex terkompres → hex biasa."""
    w = bytes_per_row * 2
    rows: list[str] = []
    cur = ""
    count = 0
    for ch in data:
        if "G" <= ch <= "Y":
            count += ord(ch) - ord("F")
        elif "g" <= ch <= "z":
            count += (ord(ch) - ord("f")) * 20
        elif ch in ",!":
            rows.append(cur + ("0" if ch == "," else "F") * (w - len(cur)))
            cur = ""
        elif ch == ":":
            rows.append(rows[-1])
        else:
            cur += ch * (count or 1)
            count = 0
            if len(cur) == w:
                rows.append(cur)
                cur = ""
    return "".join(rows)


# ---------- Susun ZPL ----------

def label_fields(col: int, job: dict, graphic: str) -> str:
    """Satu label di kolom col: gambar + barcode, di tengah label fisik."""
    x0 = COL_X[col] + (MAX_W - job["width"]) // 2
    y0 = LABEL_TOP + (MAX_H - job["height"]) // 2
    z = [f"^FO{x0},{y0}^XG{graphic},1,1^FS"]
    for b in job["barcodes"]:
        orient = "R" if b["rotate"] else "N"
        z.append(f"^FO{x0 + b['x']},{y0 + b['y']}^BY{b['module']}^BC{orient},{b['height']},N,N,N"
                 f"^FD{clean_data(b['data'])}^FS")
    return "".join(z)


def build_labels_zpl(jobs: list[dict], speed=None, darkness=None, method=None) -> str:
    """jobs = [{width, height, bytesPerRow, hex, barcodes, copies}, …] (hasil renderTemplate() di browser).
    Label dicetak berurutan: job 1 sebanyak copies-nya, lalu job 2, …; 2 label per baris kertas."""
    before, inside = printer_settings(speed, darkness, method)
    head = f"^XA^CI28^PW{PAGE_W}^LL{PAGE_H}^LH0,0{inside}"

    # urutan label → pasangan (kiri, kanan) per baris kertas; ganjil di akhir → kanan kosong.
    # Baris kertas kembar berturut-turut digabung jadi satu format dengan ^PQ n.
    seq = [i for i, job in enumerate(jobs) for _ in range(job["copies"])]
    pairs = [tuple(seq[k:k + 2]) for k in range(0, len(seq), 2)]
    formats: list[tuple[tuple, int]] = []
    for pair in pairs:
        if formats and formats[-1][0] == pair:
            formats[-1] = (pair, formats[-1][1] + 1)
        else:
            formats.append((pair, 1))
    last_use = {i: f for f, (pair, _) in enumerate(formats) for i in pair}

    # Gambar dikirim tepat sebelum format pertama yang memakainya (printer bisa langsung mulai mencetak
    # sambil menerima sisanya), dan dihapus setelah format terakhir yang memakainya (memori tidak penuh).
    out = [before]
    sent: set[int] = set()
    for f, (pair, n) in enumerate(formats):
        for i in pair:
            if i not in sent:
                sent.add(i)
                job = jobs[i]
                total = job["bytesPerRow"] * job["height"]
                out.append(f"~DG{graphic_name(i)},{total},{job['bytesPerRow']},"
                           f"{acs_compress(job['hex'], job['bytesPerRow'])}")
        fields = "".join(label_fields(col, jobs[i], graphic_name(i)) for col, i in enumerate(pair))
        out.append(f"{head}{fields}^PQ{n},0,1,Y^XZ")     # ^PQ jumlah,jeda,ulang,tanpa-jeda
        done = sorted({i for i in pair if last_use[i] == f})
        if done:
            out.append("^XA" + "".join(f"^ID{graphic_name(i)}^FS" for i in done) + "^XZ")
    out.append(f"^XA^ID{GRAPHIC_PREFIX}*.GRF^FS^XZ")      # jaga-jaga: hapus semua gambar sisa
    return "".join(out)


def build_template_zpl(job: dict, copies: int, speed=None, darkness=None, method=None) -> str:
    """Print dari Designer: satu gambar, copies label (2 per baris kertas)."""
    return build_labels_zpl([{**job, "copies": copies}], speed, darkness, method)


def check_job(job: dict) -> str | None:
    """Cek satu job dari browser. Kembalikan pesan error, atau None kalau aman dikirim ke printer."""
    if job["width"] > MAX_W or job["height"] > MAX_H:
        return (f"Ukuran label {job['width'] / 8:g} × {job['height'] / 8:g} mm lebih besar dari "
                f"label fisik {MAX_W / 8:g} × {MAX_H / 8:g} mm. Kecilkan ukuran template.")
    if job["bytesPerRow"] != (job["width"] + 7) // 8 or len(job["hex"]) != job["bytesPerRow"] * job["height"] * 2 \
            or not HEX_RE.fullmatch(job["hex"]):
        return "Data gambar label rusak"
    for b in job["barcodes"]:
        if not BARCODE_SAFE.match(b["data"]):
            return f"Barcode {b['data']!r} berisi karakter yang tidak bisa dicetak Code 128"
    return None
