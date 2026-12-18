"""Endpoint data barcode (halaman Data & Print) + daftar kode model/warna. Semua butuh login.

Hak akses (keputusan user 2026-12-17): semua pengguna boleh lihat, tambah, ubah, hapus data & kode.

Datanya besar (±650 ribu baris), jadi pencarian, filter, dan pembagian halaman dikerjakan di
server (SQL), browser hanya menerima sebagian baris.

RUMUS BARCODE ditulis SEKALI di FORMULA_SQL dan dipakai untuk: status tiap baris, filter
"hanya yang bermasalah", dan menghitung barcode saat input data baru (POST /formula).
"""
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlmodel import Session, func, select

from auth import Auth, current_user
from db import BarcodeRow, ColorRow, ModelRow, ProductionRow, SizeRow, get_session, now_iso
from live import from_thread, manager

router = APIRouter(prefix="/api/data", tags=["data"], dependencies=[Depends(current_user)])

# ---------- Rumus barcode ----------
# Genap  : kode production + kode model + kode warna + code size genap (4 karakter)      → HJKREWHT0003
# Pecahan: kode production + kode model + kode warna + code size pecahan + satuan qty    → HR2SLWHT0301
#          satuan 1 digit kalau angka size ≥ 10 dan ada huruf T (10T, 10TK), selain itu 2 digit.
#          CAST('10TK' AS INTEGER) di SQLite = 10 (angka di depan saja), CAST('F' AS INTEGER) = 0.
# Hasil NULL kalau ada kode yang belum terdaftar (model/warna/production/size tidak ada di daftar).
# Catatan: printf() & CAST teks→angka seperti ini khusus SQLite.
JOINS = """
    LEFT JOIN productions p ON p.name = b.production
    LEFT JOIN models m      ON m.name = b.model
    LEFT JOIN colors c      ON c.name = b.color
    LEFT JOIN sizes s       ON s.label = b.size
"""
FORMULA_SQL = """
    CASE
      WHEN p.code IS NULL OR m.code IS NULL OR c.code IS NULL THEN NULL
      WHEN b.kind = 'G' THEN p.code || m.code || c.code || s.code_genap
      WHEN b.qty IS NULL THEN NULL
      ELSE p.code || m.code || c.code || s.code_pecahan ||
           CASE WHEN CAST(b.size AS INTEGER) >= 10 AND instr(upper(b.size), 'T') > 0
                THEN CAST(b.qty AS TEXT) ELSE printf('%02d', b.qty) END
    END
"""
COLUMNS = ("id", "kind", "category", "production", "model", "color", "size", "qty", "item", "paint", "barcode",
           "created_at", "created_by", "updated_at", "updated_by")
SEARCH_FIELDS = {"model": ["b.model"], "color": ["b.color"], "size": ["b.size"], "barcode": ["b.barcode"],
                 "production": ["b.production"], "all": ["b.model", "b.color", "b.barcode", "b.size", "b.production"]}


def row_to_api(r) -> dict:
    """Baris hasil SQL → JSON gaya frontend. status: ok (sesuai rumus) / diff (beda) / unknown (kode belum ada)."""
    d = dict(r._mapping)
    formula = d.pop("formula")
    status = "unknown" if formula is None else ("ok" if formula == d["barcode"] else "diff")
    return {
        "id": d["id"], "kind": d["kind"], "category": d["category"], "production": d["production"],
        "model": d["model"], "color": d["color"], "size": d["size"], "qty": d["qty"], "item": d["item"] or "",
        "paint": d["paint"] or "", "barcode": d["barcode"], "formula": formula, "status": status,
        "createdAt": d["created_at"], "createdBy": d["created_by"], "updatedAt": d["updated_at"],
        "updatedBy": d["updated_by"],
    }


def select_rows(where: str = "1=1") -> str:
    cols = ", ".join(f"b.{c}" for c in COLUMNS)
    return f"SELECT {cols}, {FORMULA_SQL} AS formula FROM barcodes b {JOINS} WHERE {where}"


def like(q: str) -> str:
    """Teks cari → pola LIKE; % dan _ di teks dianggap huruf biasa."""
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def notify_others(x_conn_id: Optional[str], auth: Auth, **info):
    """Kabari PC lain bahwa data berubah (yang membuka kategori sama akan memuat ulang)."""
    from_thread(manager.broadcast, {"type": "data-changed", "by": auth.name, **info}, x_conn_id)


# ---------- Ringkasan & daftar baris ----------

@router.get("/summary")
def summary(session: Session = Depends(get_session)):
    """Kategori (urutan seperti sheet Excel) + jumlah baris genap/pecahan."""
    rows = session.execute(text(
        "SELECT category, kind, COUNT(*) AS n, MIN(id) AS first FROM barcodes GROUP BY category, kind"
    )).all()
    cats: dict[str, dict] = {}
    for cat, kind, n, first in rows:
        c = cats.setdefault(cat, {"name": cat, "G": 0, "P": 0, "first": first})
        c[kind] = n
        c["first"] = min(c["first"], first)
    ordered = sorted(cats.values(), key=lambda c: c.pop("first") if "first" in c else 0)
    return {"categories": ordered}


@router.get("/barcodes")
def list_barcodes(
    kind: Literal["G", "P"] = "G",
    category: str = "",
    q: str = "",
    field: Literal["all", "model", "color", "size", "barcode", "production"] = "all",
    status: Literal["all", "problem"] = "all",
    offset: int = Query(0, ge=0),
    limit: int = Query(200, ge=1, le=1000),
    session: Session = Depends(get_session),
):
    where = ["b.kind = :kind"]
    params: dict = {"kind": kind, "limit": limit, "offset": offset}
    if category:
        where.append("b.category = :category")
        params["category"] = category
    words = q.split()   # beberapa kata = semuanya harus ketemu (di kolom mana saja)
    for i, w in enumerate(words):
        cols = SEARCH_FIELDS[field]
        where.append("(" + " OR ".join(f"{c} LIKE :q{i} ESCAPE '\\'" for c in cols) + ")")
        params[f"q{i}"] = like(w)
    if status == "problem":   # beda dari rumus, atau kodenya belum terdaftar
        where.append(f"({FORMULA_SQL}) IS NOT b.barcode")
    cond = " AND ".join(where)
    total = session.execute(text(f"SELECT COUNT(*) FROM barcodes b {JOINS} WHERE {cond}"), params).scalar_one()
    rows = session.execute(text(select_rows(cond) + " ORDER BY b.id LIMIT :limit OFFSET :offset"), params).all()
    return {"total": total, "rows": [row_to_api(r) for r in rows]}


# ---------- Rumus untuk input baru ----------

class FormulaIn(BaseModel):
    kind: Literal["G", "P"] = "G"
    production: str = ""
    model: str = ""
    color: str = ""
    size: str = ""
    qty: Optional[int] = None


@router.post("/formula")
def formula(f: FormulaIn, session: Session = Depends(get_session)):
    """Hitung barcode dari rumus untuk isian yang sedang diketik (pakai FORMULA_SQL yang sama)."""
    params = {"kind": f.kind, "production": f.production.strip(), "model": f.model.strip(),
              "color": f.color.strip(), "size": f.size.strip(), "qty": f.qty}
    sql = f"""SELECT {FORMULA_SQL} AS formula, p.code AS pc, m.code AS mc, c.code AS cc,
                     CASE WHEN :kind = 'G' THEN s.code_genap ELSE s.code_pecahan END AS sc
              FROM (SELECT :kind AS kind, :production AS production, :model AS model, :color AS color,
                           :size AS size, :qty AS qty) b {JOINS}"""
    r = session.execute(text(sql), params).one()
    missing = [name for name, v in (("production", r.pc), ("model", r.mc), ("warna", r.cc), ("size", r.sc)) if not v]
    return {"barcode": r.formula if not missing else None, "missing": missing}


# ---------- Tambah / ubah / hapus baris ----------

class BarcodeIn(BaseModel):
    kind: Literal["G", "P"]
    category: str = Field(min_length=1, max_length=60)
    production: str = Field(min_length=1, max_length=60)
    model: str = Field(min_length=1, max_length=200)
    color: str = Field(min_length=1, max_length=200)
    size: str = Field(min_length=1, max_length=40)
    qty: Optional[int] = Field(default=None, ge=0, le=9999)
    item: str = ""
    paint: str = ""
    barcode: str = Field(min_length=1, max_length=64)


def clean(b: BarcodeIn) -> dict:
    d = b.model_dump()
    for k in ("category", "production", "model", "color", "size", "item", "paint", "barcode"):
        d[k] = d[k].strip()
    d["barcode"] = d["barcode"].upper()
    return d


def check_duplicate(session: Session, barcode: str, own_id: Optional[int] = None):
    """Barcode harus unik: barcode kembar akan bentrok di sistem scan."""
    stmt = select(BarcodeRow).where(BarcodeRow.barcode == barcode)
    if own_id is not None:
        stmt = stmt.where(BarcodeRow.id != own_id)
    other = session.exec(stmt).first()
    if other:
        jenis = "genap" if other.kind == "G" else "pecahan"
        raise HTTPException(409, f"Barcode {barcode} sudah dipakai ({jenis} {other.category}: "
                                 f"{other.model} / {other.color} / size {other.size})")


def get_api_row(session: Session, row_id: int) -> dict:
    r = session.execute(text(select_rows("b.id = :id")), {"id": row_id}).one_or_none()
    if r is None:
        raise HTTPException(404, "Baris tidak ditemukan (mungkin sudah dihapus orang lain)")
    return row_to_api(r)


@router.post("/barcodes")
def create_barcode(b: BarcodeIn, auth: Auth = Depends(current_user), session: Session = Depends(get_session),
                   x_conn_id: Optional[str] = Header(default=None)):
    d = clean(b)
    check_duplicate(session, d["barcode"])
    row = BarcodeRow(**d, created_by=auth.name)
    session.add(row)
    session.commit()
    notify_others(x_conn_id, auth, kind=d["kind"], category=d["category"])
    return get_api_row(session, row.id)


@router.put("/barcodes/{row_id}")
def update_barcode(row_id: int, b: BarcodeIn, auth: Auth = Depends(current_user),
                   session: Session = Depends(get_session), x_conn_id: Optional[str] = Header(default=None)):
    row = session.get(BarcodeRow, row_id)
    if row is None:
        raise HTTPException(404, "Baris tidak ditemukan (mungkin sudah dihapus orang lain)")
    d = clean(b)
    if d["barcode"] != row.barcode:
        check_duplicate(session, d["barcode"], row_id)
    for k, v in d.items():
        setattr(row, k, v)
    row.updated_at, row.updated_by = now_iso(), auth.name
    session.add(row)
    session.commit()
    notify_others(x_conn_id, auth, kind=d["kind"], category=d["category"])
    return get_api_row(session, row_id)


@router.delete("/barcodes/{row_id}")
def delete_barcode(row_id: int, auth: Auth = Depends(current_user), session: Session = Depends(get_session),
                   x_conn_id: Optional[str] = Header(default=None)):
    row = session.get(BarcodeRow, row_id)
    if row is not None:   # sudah tidak ada = dianggap berhasil
        kind, category = row.kind, row.category
        session.delete(row)
        session.commit()
        notify_others(x_conn_id, auth, kind=kind, category=category)
    return {"status": "deleted"}


# ---------- Daftar kode (model, warna, production, size) ----------

def code_api(r) -> dict:
    d = {"id": r.id, "name": r.name, "code": r.code, "longName": r.long_name}
    if isinstance(r, ModelRow):
        d["brand"] = r.brand
    return d


@router.get("/codes")
def list_codes(session: Session = Depends(get_session)):
    return {
        "productions": [code_api(r) for r in session.exec(select(ProductionRow).order_by(ProductionRow.id))],
        "models": [code_api(r) for r in session.exec(select(ModelRow).order_by(ModelRow.name))],
        "colors": [code_api(r) for r in session.exec(select(ColorRow).order_by(ColorRow.name))],
        "sizes": [{"label": r.label, "codeGenap": r.code_genap, "codePecahan": r.code_pecahan}
                  for r in session.exec(select(SizeRow).order_by(SizeRow.sort))],
    }


class CodeIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    code: str = Field(min_length=1, max_length=10)
    longName: Optional[str] = None
    brand: Optional[str] = None   # hanya untuk model


CODE_TABLES = {"models": (ModelRow, BarcodeRow.model, "model"), "colors": (ColorRow, BarcodeRow.color, "warna")}


def code_table(kind: str):
    if kind not in CODE_TABLES:
        raise HTTPException(404, "Daftar kode tidak dikenal")
    return CODE_TABLES[kind]


def check_code_unique(session: Session, table, c: CodeIn, own_id: Optional[int], label: str):
    for col, val, what in ((table.name, c.name, "Nama"), (table.code, c.code, "Kode")):
        stmt = select(table).where(col == val)
        if own_id is not None:
            stmt = stmt.where(table.id != own_id)
        other = session.exec(stmt).first()
        if other:
            raise HTTPException(409, f"{what} {label} '{val}' sudah dipakai oleh {other.name} ({other.code})")


def clean_code(c: CodeIn, is_model: bool) -> CodeIn:
    return CodeIn(name=c.name.strip().upper(), code=c.code.strip().upper(),
                  longName=(c.longName or "").strip() or None,
                  brand=((c.brand or "").strip().upper() or None) if is_model else None)


@router.post("/codes/{kind}")
def create_code(kind: str, c: CodeIn, auth: Auth = Depends(current_user), session: Session = Depends(get_session),
                x_conn_id: Optional[str] = Header(default=None)):
    table, _, label = code_table(kind)
    c = clean_code(c, table is ModelRow)
    check_code_unique(session, table, c, None, label)
    row = table(name=c.name, code=c.code, long_name=c.longName)
    if table is ModelRow:
        row.brand = c.brand
    session.add(row)
    session.commit()
    session.refresh(row)
    from_thread(manager.broadcast, {"type": "codes-changed", "by": auth.name}, x_conn_id)
    return code_api(row)


@router.put("/codes/{kind}/{code_id}")
def update_code(kind: str, code_id: int, c: CodeIn, auth: Auth = Depends(current_user),
                session: Session = Depends(get_session), x_conn_id: Optional[str] = Header(default=None)):
    table, barcode_col, label = code_table(kind)
    row = session.get(table, code_id)
    if row is None:
        raise HTTPException(404, f"Kode {label} tidak ditemukan")
    c = clean_code(c, table is ModelRow)
    check_code_unique(session, table, c, code_id, label)
    renamed = 0
    if c.name != row.name:
        # data barcode menyimpan NAMA model/warna → ikut diganti supaya tetap tersambung ke kodenya
        renamed = session.execute(
            text(f"UPDATE barcodes SET {barcode_col.key} = :new WHERE {barcode_col.key} = :old"),
            {"new": c.name, "old": row.name},
        ).rowcount
    row.name, row.code, row.long_name = c.name, c.code, c.longName
    if table is ModelRow:
        row.brand = c.brand
    session.add(row)
    session.commit()
    session.refresh(row)
    from_thread(manager.broadcast, {"type": "codes-changed", "by": auth.name}, x_conn_id)
    if renamed:
        from_thread(manager.broadcast, {"type": "data-changed", "by": auth.name}, x_conn_id)
    return {**code_api(row), "renamedRows": renamed}


@router.delete("/codes/{kind}/{code_id}")
def delete_code(kind: str, code_id: int, auth: Auth = Depends(current_user), session: Session = Depends(get_session),
                x_conn_id: Optional[str] = Header(default=None)):
    table, barcode_col, label = code_table(kind)
    row = session.get(table, code_id)
    if row is None:
        return {"status": "deleted"}
    used = session.exec(select(func.count()).select_from(BarcodeRow).where(barcode_col == row.name)).one()
    if used:
        jumlah = f"{used:,}".replace(",", ".")   # 1234 → 1.234
        raise HTTPException(409, f"{label.capitalize()} {row.name} masih dipakai {jumlah} baris data, "
                                 "hapus/ubah datanya dulu")
    session.delete(row)
    session.commit()
    from_thread(manager.broadcast, {"type": "codes-changed", "by": auth.name}, x_conn_id)
    return {"status": "deleted"}
