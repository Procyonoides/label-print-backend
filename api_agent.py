"""Download print agent (LabelPrintAgent.exe) dari server + versinya, untuk update agent di tiap PC.

File diambil dari hasil build: dist\\LabelPrintAgent.exe + dist\\LabelPrintAgent.version (dibuat
.\\build_agent.ps1). Tanpa login: link download dibuka langsung oleh browser (tidak bisa mengirim
token), dan exe ini bukan rahasia; servernya hanya di jaringan kantor.

Alur update (frontend): agent di PC ini versinya lebih lama dari /api/agent/latest → tautan
"Update agent" → download → double-click → agent mengganti dirinya sendiri (lihat agent.py).
"""
import os
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

router = APIRouter(prefix="/api/agent", tags=["agent"])

DIST = Path(os.environ.get("LABEL_AGENT_DIST", Path(__file__).resolve().parent / "dist"))
EXE = DIST / "LabelPrintAgent.exe"
VERSION_FILE = DIST / "LabelPrintAgent.version"


def latest_version() -> str | None:
    try:
        return VERSION_FILE.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


@router.get("/latest")
def latest():
    """Versi agent yang bisa di-download dari server ini (null kalau belum di-build)."""
    if not EXE.is_file():
        return {"version": None, "size": 0}
    return {"version": latest_version(), "size": EXE.stat().st_size}


@router.get("/download")
def download():
    if not EXE.is_file():
        raise HTTPException(404, "LabelPrintAgent.exe belum di-build di server (.\\build_agent.ps1)")
    return FileResponse(EXE, media_type="application/vnd.microsoft.portable-executable",
                        filename="LabelPrintAgent.exe", headers={"Cache-Control": "no-cache"})
