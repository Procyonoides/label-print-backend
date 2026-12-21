"""Import Excel TEMPLATE BARCODE dari halaman Data. Semua pengguna boleh (keputusan user 2026-12-21).

1. POST /upload?name=…  body = isi file .xlsx mentah → disimpan sementara, dicek (GENAP/PECAHAN, sheet).
2. POST /start {files: [id, …]}  → import jalan di belakang (satu import dalam satu waktu).
3. GET  /status  → progres import yang sedang/terakhir jalan + import terakhir yang berhasil.
Selesai → semua PC dikabari lewat WebSocket (data-changed reloaded, codes-changed) dan memuat ulang.
Isi & cara kerja import: lihat excel_import.py.
"""
import asyncio
import logging
import threading
import time
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import text as sql
from sqlmodel import Session, select
from starlette.concurrency import run_in_threadpool

from api_data import FORMULA_SQL, JOINS
from auth import Auth, current_user
from db import DATA_DIR, ImportLogRow, engine, get_session, now_iso
from excel_import import ExcelError, check_file, import_files
from live import manager

router = APIRouter(prefix="/api/data/import-excel", tags=["data"], dependencies=[Depends(current_user)])
log = logging.getLogger("uvicorn.error")

UPLOAD_DIR = DATA_DIR / "import-tmp"
MAX_BYTES = 200 * 1024 * 1024   # file PECAHAN ±52 MB
UPLOAD_TTL = 2 * 3600           # file upload yang tidak jadi diimport dihapus setelah 2 jam

uploads: dict[str, dict] = {}   # id → {path, name, sizeBytes, kind, categories, rowsEstimate, at}
job: dict = {"state": "idle"}   # idle / running / done / error
_lock = threading.Lock()
_tasks: set = set()             # simpan referensi task supaya tidak dibuang garbage collector


def import_running() -> bool:
    return job.get("state") == "running"


def _cleanup():
    """Buang file upload lama (termasuk sisa sebelum uvicorn di-restart)."""
    limit = time.time() - UPLOAD_TTL
    for fid, u in list(uploads.items()):
        if u["at"] < limit:
            uploads.pop(fid, None)
            u["path"].unlink(missing_ok=True)
    if UPLOAD_DIR.exists() and not import_running():
        known = {u["path"] for u in uploads.values()}
        for p in UPLOAD_DIR.iterdir():
            if p not in known and p.stat().st_mtime < limit:
                p.unlink(missing_ok=True)


def _public(u: dict, fid: str) -> dict:
    return {"id": fid, "name": u["name"], "sizeBytes": u["sizeBytes"], "kind": u["kind"],
            "categories": u["categories"], "rowsEstimate": u["rowsEstimate"]}


@router.post("/upload")
async def upload(request: Request, name: str = Query("", max_length=255)):
    """Body = isi file .xlsx mentah (application/octet-stream)."""
    _cleanup()
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    fid = uuid.uuid4().hex
    path = UPLOAD_DIR / f"{fid}.xlsx"
    size = 0
    try:
        with path.open("wb") as f:
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_BYTES:
                    raise HTTPException(status_code=413, detail="File terlalu besar (maks 200 MB)")
                f.write(chunk)
        if size == 0:
            raise HTTPException(status_code=400, detail="File kosong")
        try:
            info = await run_in_threadpool(check_file, path)
        except ExcelError as e:
            raise HTTPException(status_code=400, detail=str(e))
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    uploads[fid] = {"path": path, "name": name or "file.xlsx", "sizeBytes": size, "at": time.time(), **info}
    return _public(uploads[fid], fid)


class StartIn(BaseModel):
    files: list[str]


def _status() -> dict:
    return {k: v for k, v in job.items()}


@router.post("/start")
async def start(body: StartIn, auth: Auth = Depends(current_user)):
    with _lock:
        if import_running():
            raise HTTPException(status_code=409, detail=f"{job['by']} sedang mengimport Excel. Tunggu sampai selesai.")
        chosen = [uploads.get(fid) for fid in body.files]
        if not chosen or any(u is None for u in chosen):
            raise HTTPException(status_code=400, detail="File upload sudah tidak ada (kedaluwarsa?). Pilih file lagi.")
        kinds = [u["kind"] for u in chosen]
        if len(set(kinds)) != len(kinds):
            raise HTTPException(status_code=400, detail="Pilih paling banyak satu file GENAP dan satu file PECAHAN")
        for fid in body.files:
            uploads.pop(fid, None)
        job.clear()
        job.update(state="running", by=auth.name, startedAt=now_iso(), message="Mulai…", rows=0,
                   rowsEstimate=sum(u["rowsEstimate"] for u in chosen),
                   files=[{"name": u["name"], "kind": u["kind"]} for u in chosen])
    task = asyncio.create_task(_run({u["kind"]: u["path"] for u in chosen}, auth.name, list(job["files"])))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    await manager.broadcast({"type": "data-import", "state": "running", "by": auth.name})
    return _status()


def _work(files: dict, by: str, file_info: list) -> dict:
    stage_path = UPLOAD_DIR / f"stage-{uuid.uuid4().hex}.db"
    result = import_files(files, stage_path, lambda msg, n: job.update(message=msg, rows=n))
    job.update(message="Memeriksa barcode (rumus)…")
    with engine.connect() as c:
        rows = c.execute(sql(f"SELECT b.kind, COUNT(*) FROM barcodes b {JOINS} "
                             f"WHERE ({FORMULA_SQL}) IS NOT b.barcode GROUP BY b.kind")).all()
    result["problems"] = {k: n for k, n in rows if k in files}
    with Session(engine) as s:
        s.add(ImportLogRow(by=by, files=file_info, result=result))
        s.commit()
    return result


async def _run(files: dict, by: str, file_info: list):
    try:
        result = await run_in_threadpool(_work, files, by, file_info)
        job.update(state="done", finishedAt=now_iso(), message="Selesai", result=result)
    except ExcelError as e:
        job.update(state="error", finishedAt=now_iso(), error=str(e))
    except Exception as e:   # noqa: BLE001 — apa pun error-nya, tampilkan ke pengguna & catat di log
        log.exception("Import Excel gagal")
        job.update(state="error", finishedAt=now_iso(), error=f"Import gagal: {e}")
    finally:
        for p in files.values():
            p.unlink(missing_ok=True)
    if job["state"] == "done":
        await manager.broadcast({"type": "data-changed", "reloaded": True, "by": by})
        await manager.broadcast({"type": "codes-changed"})
    await manager.broadcast({"type": "data-import", "state": job["state"], "by": by})


@router.get("/status")
def status(session: Session = Depends(get_session)):
    last = session.exec(select(ImportLogRow).order_by(ImportLogRow.id.desc()).limit(1)).first()
    return {
        "job": _status(),
        "last": last and {"at": last.at, "by": last.by, "files": last.files, "rows": last.result.get("rows", {})},
    }
