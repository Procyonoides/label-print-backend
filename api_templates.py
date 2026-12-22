"""Endpoint template desain (halaman Designer). Semua butuh login.

Simpan ditolak (409) kalau template sedang dikunci (diedit) orang lain.
Setelah simpan/hapus, semua PC lain dikabari lewat WebSocket supaya tampilannya ikut berubah.

Nama field di API memakai gaya frontend (widthMm, updatedAt),
sedangkan kolom database memakai gaya Python (width_mm, updated_at).
"""
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import literal_column
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select
from starlette.concurrency import run_in_threadpool

from auth import Auth, current_user, require_admin
from db import TemplateRow, get_session, now_iso
from lbl_import import LblError, read_lbl
from live import from_thread, manager

router = APIRouter(prefix="/api/templates", tags=["templates"], dependencies=[Depends(current_user)])

# urutan = urutan dibuat (rowid bawaan SQLite), supaya daftar template tidak teracak
ROWID = literal_column("templates.rowid")


class TemplateIn(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=200)
    widthMm: float = Field(gt=0, le=500)
    heightMm: float = Field(gt=0, le=2000)
    elements: list[dict] = []
    category: Optional[Literal["barcode", "sticker", "cu"]] = None   # tab di Designer (cu = stiker CU)


def to_api(row: TemplateRow) -> dict:
    return {
        "id": row.id,
        "name": row.name,
        "widthMm": row.width_mm,
        "heightMm": row.height_mm,
        "elements": row.elements,
        "category": row.category,
        "updatedAt": row.updated_at,
        "updatedBy": row.updated_by,
    }


def upsert(session: Session, t: TemplateIn, by: Optional[str] = None) -> TemplateRow:
    """Simpan template: update kalau id sudah ada, tambah baru kalau belum (belum di-commit)."""
    row = session.get(TemplateRow, t.id)
    if row is None:
        row = TemplateRow(id=t.id, name=t.name, width_mm=t.widthMm, height_mm=t.heightMm, elements=t.elements,
                          category=t.category, updated_by=by)
    else:
        row.name, row.width_mm, row.height_mm = t.name, t.widthMm, t.heightMm
        row.elements = t.elements
        if t.category is not None:   # klien lama tidak mengirim category → jangan dihapus
            row.category = t.category
        row.updated_at = now_iso()
        row.updated_by = by
    session.add(row)
    return row


@router.get("")
def list_templates(session: Session = Depends(get_session)):
    rows = session.exec(select(TemplateRow).order_by(ROWID)).all()
    return {"templates": [to_api(r) for r in rows]}


@router.put("/{template_id}")
def save_template(
    template_id: str,
    t: TemplateIn,
    auth: Auth = Depends(current_user),
    session: Session = Depends(get_session),
    x_conn_id: Optional[str] = Header(default=None),   # koneksi WebSocket pengirim (tidak perlu dikabari)
):
    if t.id != template_id:
        raise HTTPException(status_code=400, detail="id di URL dan di body berbeda")
    lock = manager.holder(template_id)
    if lock and lock.sid != auth.sid:
        raise HTTPException(status_code=409, detail=f"Template sedang diedit oleh {lock.name}")
    try:
        row = upsert(session, t, by=auth.name)
        session.commit()
    except IntegrityError:
        # dua simpan template BARU dengan id sama datang bersamaan → yang kalah diulang sebagai update
        session.rollback()
        row = upsert(session, t, by=auth.name)
        session.commit()
    session.refresh(row)
    data = to_api(row)
    from_thread(manager.broadcast, {"type": "template-saved", "template": data, "by": auth.name}, x_conn_id)
    return data


@router.delete("/{template_id}")
def delete_template(
    template_id: str,
    auth: Auth = Depends(require_admin),
    session: Session = Depends(get_session),
    x_conn_id: Optional[str] = Header(default=None),
):
    lock = manager.holder(template_id)
    if lock and lock.sid != auth.sid:
        raise HTTPException(status_code=409, detail=f"Template sedang diedit oleh {lock.name}")
    row = session.get(TemplateRow, template_id)
    if row is not None:   # sudah tidak ada = dianggap berhasil
        session.delete(row)
        session.commit()
        from_thread(manager.broadcast, {"type": "template-deleted", "templateId": template_id, "by": auth.name},
                    x_conn_id)
    return {"status": "deleted"}


MAX_LBL_BYTES = 60 * 1024 * 1024   # file .lbl asli paling besar ±11 MB (gambar disimpan tanpa kompresi)


@router.post("/import-lbl")
async def import_lbl(request: Request):
    """Body = isi file ZebraDesigner .lbl mentah. Hanya dibaca → objek dalam mm (lihat lbl_import.py);
    frontend yang menyusunnya jadi template dan menyimpannya seperti template baru biasa."""
    data = await request.body()
    if len(data) > MAX_LBL_BYTES:
        raise HTTPException(status_code=413, detail="File terlalu besar")
    try:
        return await run_in_threadpool(read_lbl, data)   # ±0,1–1 detik: jangan menahan WebSocket
    except LblError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception:
        raise HTTPException(status_code=400, detail="File .lbl tidak bisa dibaca (format belum dikenal)")
