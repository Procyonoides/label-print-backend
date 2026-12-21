"""Endpoint data barcode (halaman Data & Print) + daftar kode model/warna. Semua butuh login. HANYA BACA.

Keputusan user 2026-12-21 ("Plan A"): Excel TEMPLATE BARCODE = sumber utama data. Data & kode tidak
diubah per baris di aplikasi lagi (endpoint tambah/ubah/hapus & /formula dihapus); perubahan masuk
lewat import Excel (api_import.py, semua pengguna).

Datanya besar (±650 ribu baris), jadi pencarian, filter, dan pembagian halaman dikerjakan di
server (SQL), browser hanya menerima sebagian baris.

RUMUS BARCODE ditulis SEKALI di FORMULA_SQL dan dipakai untuk: status tiap baris, filter
"hanya yang bermasalah", dan jumlah baris bermasalah setelah import.
"""
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import text
from sqlmodel import Session, select

from auth import current_user
from db import ColorRow, ModelRow, ProductionRow, SizeRow, get_session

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


# ---------- Ringkasan & daftar baris ----------

@router.get("/summary")
def summary(production: str = "", session: Session = Depends(get_session)):
    """Kategori (urutan seperti sheet Excel) + jumlah baris genap/pecahan, dan daftar production yang ada di data.

    production diisi → jumlah per kategori hanya menghitung production itu (filter halaman Print).
    Kategori tanpa baris production itu tetap ikut (jumlah 0) supaya tab tidak hilang-muncul.
    """
    rows = session.execute(text(
        "SELECT category, kind, production, COUNT(*) AS n, MIN(id) AS first FROM barcodes"
        " GROUP BY category, kind, production"
    )).all()
    cats: dict[str, dict] = {}
    prods: dict[str, dict] = {}
    for cat, kind, prod, n, first in rows:
        c = cats.setdefault(cat, {"name": cat, "G": 0, "P": 0, "first": first})
        c["first"] = min(c["first"], first)
        if not production or prod == production:
            c[kind] += n
        name = prod or ""
        p = prods.setdefault(name, {"name": name, "G": 0, "P": 0})
        p[kind] += n
    ordered = sorted(cats.values(), key=lambda c: c["first"])
    for c in ordered:
        del c["first"]
    # urutan production = urutan di sheet LIST (tabel productions); yang tidak ada di LIST di belakang
    order = {r.name: i for i, r in enumerate(session.exec(select(ProductionRow).order_by(ProductionRow.id)))}
    productions = sorted(prods.values(), key=lambda p: (order.get(p["name"], len(order)), p["name"]))
    return {"categories": ordered, "productions": [p for p in productions if p["name"]]}


@router.get("/barcodes")
def list_barcodes(
    kind: Literal["G", "P"] = "G",
    category: str = "",
    production: str = "",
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
    if production:   # filter production halaman Print (nama persis, mis. HSK R)
        where.append("b.production = :production")
        params["production"] = production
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
