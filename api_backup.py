"""Backup/restore seluruh database & export/import template (halaman Pengaturan).

- Backup  = download file database utuh (.db). Restore = ganti seluruh isi database dengan file itu.
- Export  = template desain saja dalam JSON (bisa dibaca, bisa dipindah ke PC/server lain).
  Import  = masukkan template dari file JSON: gabung (merge) atau ganti semua (replace).
Semua khusus admin. Akun pengguna & sesi login TIDAK ikut ditimpa saat restore.
Setelah restore/import, semua kunci dilepas dan semua PC disuruh memuat ulang template.
"""
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel
from sqlmodel import Session, delete, func, select

from api_import import import_running
from api_templates import ROWID, TemplateIn, to_api, upsert
from auth import Auth, require_admin
from db import ACCOUNT_TABLES, BACKUP_DIR, DB_PATH, TemplateRow, engine, get_session, init_db, now_iso
from live import from_thread, manager

router = APIRouter(prefix="/api/db", tags=["database"], dependencies=[Depends(require_admin)])

MAX_AUTO_BACKUPS = 20
MAX_RESTORE_BYTES = 200 * 1024 * 1024   # 200 MB


def stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def db_bytes() -> bytes:
    """Salinan database yang konsisten (aman walau sedang dipakai)."""
    # closing(): di Python, "with sqlite3.connect()" TIDAK menutup koneksi (file tetap terkunci di Windows)
    with closing(sqlite3.connect(DB_PATH)) as conn:
        return conn.serialize()


def read_tables(conn: sqlite3.Connection, tables: list[str]) -> dict:
    """Ambil isi beberapa tabel apa adanya: {tabel: (kolom, baris)}."""
    out = {}
    for t in tables:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone():
            cols = [r[1] for r in conn.execute(f"PRAGMA table_info({t})")]
            out[t] = (cols, conn.execute(f"SELECT {', '.join(cols)} FROM {t}").fetchall())
    return out


def write_tables(conn: sqlite3.Connection, data: dict):
    """Ganti isi tabel dengan data dari read_tables (urutan hapus dibalik karena relasi sesi → pengguna)."""
    for t in reversed(list(data)):
        conn.execute(f"DELETE FROM {t}")
    for t, (cols, rows) in data.items():
        marks = ", ".join("?" * len(cols))
        conn.executemany(f"INSERT INTO {t} ({', '.join(cols)}) VALUES ({marks})", rows)
    conn.commit()


def save_auto_backup(reason: str) -> Path:
    """Simpan salinan database ke data/backups, buang yang terlama kalau lebih dari batas."""
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    path = BACKUP_DIR / f"label-{stamp()}-{reason}.db"
    path.write_bytes(db_bytes())
    old = sorted(BACKUP_DIR.glob("label-*.db"))[:-MAX_AUTO_BACKUPS]
    for p in old:
        p.unlink(missing_ok=True)
    return path


@router.get("/info")
def info(session: Session = Depends(get_session)):
    backups = sorted(BACKUP_DIR.glob("label-*.db"), reverse=True) if BACKUP_DIR.exists() else []
    return {
        "path": str(DB_PATH),
        "sizeBytes": DB_PATH.stat().st_size if DB_PATH.exists() else 0,
        "templates": session.exec(select(func.count()).select_from(TemplateRow)).one(),
        "autoBackups": [{"name": p.name, "sizeBytes": p.stat().st_size} for p in backups],
    }


# ---------- Backup / restore database utuh ----------

@router.get("/backup")
def backup():
    data = db_bytes()
    return Response(
        content=data,
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="label-backup-{stamp()}.db"'},
    )


@router.post("/restore")
async def restore(request: Request):
    """Body = isi file .db mentah (application/octet-stream)."""
    if import_running():
        raise HTTPException(status_code=409, detail="Sedang ada import Excel. Tunggu sampai selesai, lalu coba lagi.")
    data = await request.body()
    if len(data) > MAX_RESTORE_BYTES:
        raise HTTPException(status_code=413, detail="File terlalu besar")
    if not data.startswith(b"SQLite format 3\x00"):
        raise HTTPException(status_code=400, detail="Bukan file database SQLite (.db) yang valid")

    # buka file upload langsung di memori (tanpa file sementara), cek dulu isinya
    with closing(sqlite3.connect(":memory:")) as src:
        try:
            src.deserialize(data)
            ok = src.execute("PRAGMA integrity_check").fetchone()[0]
            has_tpl = src.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='templates'"
            ).fetchone()
        except sqlite3.DatabaseError as e:
            raise HTTPException(status_code=400, detail=f"File database rusak: {e}")
        if ok != "ok":
            raise HTTPException(status_code=400, detail=f"File database rusak: {ok}")
        if not has_tpl:
            raise HTTPException(status_code=400, detail="File ini bukan backup aplikasi Label Print (tabel templates tidak ada)")

        # amankan isi sekarang dulu, baru timpa
        safety = save_auto_backup("sebelum-restore")
        engine.dispose()   # tutup koneksi lama supaya database bisa ditimpa
        with closing(sqlite3.connect(DB_PATH)) as dst:
            accounts = read_tables(dst, ACCOUNT_TABLES)   # akun & sesi sekarang dipertahankan
            src.backup(dst)

    init_db()   # kalau backup lama belum punya tabel baru, tabelnya dibuat
    with closing(sqlite3.connect(DB_PATH)) as conn:
        write_tables(conn, accounts)
    await manager.clear_locks()
    await manager.broadcast({"type": "templates-reloaded", "reason": "restore"})
    return {"status": "restored", "autoBackup": safety.name}


# ---------- Export / import template (JSON) ----------

@router.get("/export")
def export_templates(session: Session = Depends(get_session)):
    rows = session.exec(select(TemplateRow).order_by(ROWID)).all()
    return {
        "app": "label-print",
        "kind": "templates",
        "version": 1,
        "exportedAt": now_iso(),
        "templates": [to_api(r) for r in rows],
    }


class ImportRequest(BaseModel):
    mode: Literal["merge", "replace"] = "merge"
    templates: list[TemplateIn]


@router.post("/import")
def import_templates(req: ImportRequest, auth: Auth = Depends(require_admin), session: Session = Depends(get_session)):
    if not req.templates:
        raise HTTPException(status_code=400, detail="File tidak berisi template")
    safety = save_auto_backup("sebelum-import")
    if req.mode == "replace":
        session.exec(delete(TemplateRow))
    for t in req.templates:
        upsert(session, t, by=auth.name)
    session.commit()
    from_thread(manager.clear_locks)
    from_thread(manager.broadcast, {"type": "templates-reloaded", "reason": "import"})
    return {"status": "imported", "count": len(req.templates), "mode": req.mode, "autoBackup": safety.name}
