"""Database SQLite aplikasi label-print.

Semua data disimpan di satu file: data/label.db (dibuat otomatis saat backend jalan).
Pakai SQLModel supaya kalau nanti pindah ke SQL Server/PostgreSQL cukup ganti DB_URL.
"""
import os
from datetime import datetime
from pathlib import Path

from typing import Optional

from sqlalchemy import JSON, Column, Index, text
from sqlmodel import Field, Session, SQLModel, create_engine, select

# Lokasi database bisa diganti lewat environment variable LABEL_DB (misal untuk tes)
DB_PATH = Path(os.environ.get("LABEL_DB", Path(__file__).parent / "data" / "label.db")).resolve()
DATA_DIR = DB_PATH.parent
BACKUP_DIR = DATA_DIR / "backups"   # backup otomatis sebelum restore/import
DB_URL = f"sqlite:///{DB_PATH}"

# check_same_thread=False: FastAPI bisa memakai koneksi dari thread berbeda.
# timeout=30: kalau database sedang ditulis (mis. import Excel menukar ±650 ribu baris dalam beberapa
# detik), tunggu sampai selesai daripada langsung error "database is locked".
engine = create_engine(DB_URL, connect_args={"check_same_thread": False, "timeout": 30})


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


# ---------- Tabel ----------

class TemplateRow(SQLModel, table=True):
    """Satu desain label/stiker dari halaman Designer."""
    __tablename__ = "templates"

    id: str = Field(primary_key=True)
    name: str
    width_mm: float
    height_mm: float
    # daftar elemen (teks, barcode, kotak, gambar, ...) disimpan apa adanya sebagai JSON
    elements: list[dict] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)
    updated_by: Optional[str] = None   # nama pengguna yang terakhir menyimpan
    # jenis untuk tab Designer: "barcode" (label isi data, mis. QC PASS) / "sticker".
    # Kosong (template lama) → frontend menebak: memakai data = barcode, selain itu stiker
    category: Optional[str] = None


class UserRow(SQLModel, table=True):
    """Akun pengguna. Password tidak disimpan asli, hanya hash-nya."""
    __tablename__ = "users"

    id: Optional[int] = Field(default=None, primary_key=True)
    username: str = Field(unique=True, index=True)
    display_name: str
    password_hash: str
    role: str = "user"          # "admin" atau "user"
    active: bool = True
    created_at: str = Field(default_factory=now_iso)


class SessionRow(SQLModel, table=True):
    """Sesi login. Yang disimpan hash token, jadi token asli hanya ada di browser."""
    __tablename__ = "sessions"

    id: str = Field(primary_key=True)          # sha256(token)
    user_id: int = Field(foreign_key="users.id", index=True)
    created_at: float                          # detik (time.time())
    last_seen: float                           # diperbarui saat ada aktivitas


# ---------- Data barcode (diisi dari Excel template lewat import_excel.py) ----------

class ProductionRow(SQLModel, table=True):
    """Kode production: HSK R → HR (nama panjang mis. PT HSK REMBANG, untuk file sistem scan)."""
    __tablename__ = "productions"

    id: Optional[int] = Field(default=None, primary_key=True)
    name: str = Field(unique=True, index=True)   # HSK R
    code: str                                    # HR
    long_name: Optional[str] = None              # PT HSK REMBANG


class ModelRow(SQLModel, table=True):
    """Model + kode 3 huruf. Brand ditentukan per model (tidak ada di Excel, diisi belakangan)."""
    __tablename__ = "models"

    id: Optional[int] = Field(default=None, primary_key=True)
    name: str = Field(unique=True, index=True)   # BLKR QUESTAR RIDE
    code: str                                    # BLC
    long_name: Optional[str] = None              # BLOKER QUESTAR RIDE
    brand: Optional[str] = None                  # ADIDAS, NB, ...


class ColorRow(SQLModel, table=True):
    """Warna + kode 3 huruf."""
    __tablename__ = "colors"

    id: Optional[int] = Field(default=None, primary_key=True)
    name: str = Field(unique=True, index=True)   # WHITE/VAP PINK
    code: str                                    # WVP
    long_name: Optional[str] = None              # WHITE / VAPOUR PINK


class SizeRow(SQLModel, table=True):
    """Label size → code size. Genap 4 karakter (3T → 003T), pecahan 2+ karakter (3T → 3T)."""
    __tablename__ = "sizes"

    id: Optional[int] = Field(default=None, primary_key=True)
    label: str = Field(unique=True, index=True)  # 3 M / 3T W
    code_genap: Optional[str] = None             # 0003
    code_pecahan: Optional[str] = None           # 03
    sort: int = 0                                # urutan tampil (urutan di sheet LIST)


class BarcodeRow(SQLModel, table=True):
    """Satu baris data label = satu barcode. kind G = genap (qty ikat penuh), P = pecahan (qty sisa)."""
    __tablename__ = "barcodes"
    # index gabungan: daftar per kategori & ringkasan jumlah per kategori jadi cepat
    __table_args__ = (Index("ix_barcodes_category_kind", "category", "kind"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    kind: str                                    # "G" / "P"
    category: str                                # nama sheet tanpa "DATA ": IP, BLOKER, GOODSOLE (RETURN), ...
    production: str                              # HSK R
    model: str = Field(index=True)
    color: str
    size: str                                    # label size apa adanya
    qty: Optional[int] = None
    item: Optional[str] = None                   # kolom item di Excel (GOODSOLE untuk RETURN/REPRO)
    paint: Optional[str] = None
    barcode: str = Field(index=True)             # barcode riil (disimpan apa adanya, sudah terdaftar di sistem scan)
    created_at: str = Field(default_factory=now_iso)
    created_by: Optional[str] = None             # "import" untuk data dari Excel
    updated_at: Optional[str] = None
    updated_by: Optional[str] = None


class ImportLogRow(SQLModel, table=True):
    """Riwayat import Excel dari halaman Data (siapa, kapan, file apa, hasilnya)."""
    __tablename__ = "import_log"

    id: Optional[int] = Field(default=None, primary_key=True)
    at: str = Field(default_factory=now_iso)
    by: str
    files: list[dict] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))   # [{name, kind}]
    result: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))


DATA_TABLES = ["barcodes", "sizes", "colors", "models", "productions"]

# tabel yang TIDAK ikut ditimpa saat restore (akun & sesi login tetap seperti sekarang)
ACCOUNT_TABLES = ["users", "sessions"]


def _add_missing_columns():
    """Database lama dibuat sebelum kolom baru ada → tambahkan kolomnya (SQLite: ALTER TABLE)."""
    wanted = {"templates": {"updated_by": "TEXT", "category": "TEXT"}}
    with engine.begin() as conn:
        for table, cols in wanted.items():
            have = {r[1] for r in conn.execute(text(f"PRAGMA table_info({table})"))}
            for col, typ in cols.items():
                if col not in have:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {typ}"))


def init_db():
    """Buat folder & tabel kalau belum ada. Aman dipanggil berkali-kali."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    SQLModel.metadata.create_all(engine)
    _add_missing_columns()


def get_session():
    """Dipakai FastAPI (Depends): buka sesi per request, tutup otomatis."""
    with Session(engine) as session:
        yield session


__all__ = ["engine", "init_db", "get_session", "TemplateRow", "UserRow", "SessionRow", "select", "Session",
           "ProductionRow", "ModelRow", "ColorRow", "SizeRow", "BarcodeRow", "ImportLogRow",
           "now_iso", "DB_PATH", "BACKUP_DIR", "ACCOUNT_TABLES", "DATA_TABLES"]
