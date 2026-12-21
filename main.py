import asyncio
import os
from pathlib import Path
from contextlib import asynccontextmanager
from typing import Literal, Optional

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles
import printing
from printing import send_raw
from label_qc import DARKNESS_RANGE, SPEED_RANGE, build_zpl
import label_template
import label_ruler
from db import init_db
import api_templates
import api_data
import api_import
import api_backup
import api_agent
import api_live
import auth
from auth import current_user

init_db()   # buat data/label.db & tabel kalau belum ada


@asynccontextmanager
async def lifespan(app: FastAPI):
    # tugas latar: logout otomatis sesi yang tidak aktif
    task = asyncio.create_task(api_live.sweep_sessions())
    yield
    task.cancel()


app = FastAPI(lifespan=lifespan)
app.include_router(auth.router)
app.include_router(auth.users_router)
app.include_router(api_templates.router)
app.include_router(api_data.router)
app.include_router(api_import.router)
app.include_router(api_agent.router)
app.include_router(api_backup.router)
app.include_router(api_live.router)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition"],   # supaya browser bisa baca nama file backup
)


@app.get("/api/health")
def health():
    return {"status": "ok"}

@app.get("/api/printers", dependencies=[Depends(current_user)])
def list_printers():
    return {"printers": printing.list_printers()}



# ---------- Cetak ----------
# Tiap jenis cetakan punya 2 endpoint dengan isi permintaan yang sama:
#   /api/print-…  → server membuat ZPL lalu langsung mengirim ke printer di PC server
#   /api/zpl/…    → server hanya membuat ZPL; browser meneruskannya ke print agent di PC-nya sendiri
# (field `printer` di /api/zpl/… boleh ada, diabaikan)

def send_or_500(printer: str, zpl: str):
    try:
        send_raw(printer, zpl.encode("utf-8"))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Gagal kirim ke printer {printer!r}: {e}")


Method = Optional[Literal["T", "D"]]   # T = thermal transfer, D = direct thermal, None = ikuti printer
Speed = Optional[int]
Darkness = Optional[int]


# ---------- Tes printer (kotak KIRI/KANAN) ----------

TEST_ZPL = (
    "^XA"
    "^PW832"
    "^LH0,0"
    "^FO8,8^GB400,584,3^FS"
    "^FO424,8^GB400,584,3^FS"
    "^FO30,40^A0N,50,50^FDKIRI^FS"
    "^FO446,40^A0N,50,50^FDKANAN^FS"
    "^XZ"
)


class PrintTestRequest(BaseModel):
    printer: str


@app.post("/api/zpl/test", dependencies=[Depends(current_user)])
def zpl_test():
    return {"zpl": TEST_ZPL}


@app.post("/api/print-test", dependencies=[Depends(current_user)])
def print_test(req: PrintTestRequest):
    send_or_500(req.printer, TEST_ZPL)
    return {"status": "sent"}


# ---------- Penggaris kalibrasi ----------

class RulerJob(BaseModel):
    method: Method = None


class PrintRulerRequest(RulerJob):
    printer: str


@app.post("/api/zpl/ruler", dependencies=[Depends(current_user)])
def zpl_ruler(req: RulerJob):
    return {"zpl": label_ruler.ruler_zpl(req.method)}


@app.post("/api/print-ruler", dependencies=[Depends(current_user)])
def print_ruler(req: PrintRulerRequest):
    """Tes cetak penggaris (mm) untuk mengukur posisi label di kertas (kalibrasi)."""
    send_or_500(req.printer, label_ruler.ruler_zpl(req.method))
    return {"status": "sent"}


# ---------- QC PASS layout lama (label_qc.py) ----------

class QcLabel(BaseModel):
    model: str
    color: str
    size: str
    prd: str
    item: str
    qty: int
    barcode: str
    copies: int = 1


class QcJob(BaseModel):
    labels: list[QcLabel]
    # None = ikuti pengaturan printer
    speed: Speed = Field(default=None, ge=SPEED_RANGE[0], le=SPEED_RANGE[1])
    darkness: Darkness = Field(default=None, ge=DARKNESS_RANGE[0], le=DARKNESS_RANGE[1])
    method: Method = None


class PrintQcRequest(QcJob):
    printer: str


def qc_zpl(req: QcJob) -> str:
    labels = []
    for lb in req.labels:
        labels += [lb.model_dump()] * lb.copies   # ulangi sesuai copies
    return build_zpl(labels, speed=req.speed, darkness=req.darkness, method=req.method)


@app.post("/api/zpl/qc", dependencies=[Depends(current_user)])
def zpl_qc(req: QcJob):
    return {"zpl": qc_zpl(req)}


@app.post("/api/print-qc", dependencies=[Depends(current_user)])
def print_qc(req: PrintQcRequest):
    zpl = qc_zpl(req)
    send_or_500(req.printer, zpl)
    return {"status": "sent", "zpl": zpl}


# ---------- Label custom dari Designer ----------

class TemplateBarcode(BaseModel):
    x: int = Field(ge=0)
    y: int = Field(ge=0)
    height: int = Field(ge=1, le=600)
    module: int = Field(ge=1, le=10)
    data: str = Field(min_length=1, max_length=80)
    rotate: bool = False


class TemplateJob(BaseModel):
    copies: int = Field(ge=1, le=5000)
    width: int = Field(ge=8)               # ukuran gambar (dots), dibuat browser (lib/labelRaster.ts)
    height: int = Field(ge=8)
    bytesPerRow: int
    hex: str
    barcodes: list[TemplateBarcode] = []
    speed: Speed = Field(default=None, ge=SPEED_RANGE[0], le=SPEED_RANGE[1])
    darkness: Darkness = Field(default=None, ge=DARKNESS_RANGE[0], le=DARKNESS_RANGE[1])
    method: Method = None


class PrintTemplateRequest(TemplateJob):
    printer: str


def template_zpl(req: TemplateJob) -> str:
    """Designer: satu gambar label, copies label."""
    # label lebih besar dari label fisik (50 × 74 mm) akan terpotong / menimpa kolom sebelah
    err = label_template.check_job(req.model_dump())
    if err:
        raise HTTPException(400, err)
    return label_template.build_template_zpl(req.model_dump(), req.copies, req.speed, req.darkness, req.method)


@app.post("/api/zpl/template", dependencies=[Depends(current_user)])
def zpl_template(req: TemplateJob):
    return {"zpl": template_zpl(req), "rows": (req.copies + 1) // 2}


@app.post("/api/print-template", dependencies=[Depends(current_user)])
def print_template(req: PrintTemplateRequest):
    send_or_500(req.printer, template_zpl(req))
    return {"status": "sent", "rows": (req.copies + 1) // 2}


# ---------- Template Designer + data (halaman Print) ----------

class LabelJob(BaseModel):
    """Satu label yang isinya beda (satu baris data), digambar browser dari template."""
    width: int = Field(ge=8)
    height: int = Field(ge=8)
    bytesPerRow: int
    hex: str
    barcodes: list[TemplateBarcode] = []
    copies: int = Field(default=1, ge=1, le=999)


class LabelsJob(BaseModel):
    labels: list[LabelJob] = Field(min_length=1, max_length=2000)
    speed: Speed = Field(default=None, ge=SPEED_RANGE[0], le=SPEED_RANGE[1])
    darkness: Darkness = Field(default=None, ge=DARKNESS_RANGE[0], le=DARKNESS_RANGE[1])
    method: Method = None


class PrintLabelsRequest(LabelsJob):
    printer: str


def labels_zpl(req: LabelsJob) -> tuple[str, int]:
    """Halaman Print dengan template Designer: tiap baris data = satu gambar label. → (zpl, jumlah label)"""
    jobs = [lb.model_dump() for lb in req.labels]
    for i, job in enumerate(jobs):
        err = label_template.check_job(job)
        if err:
            raise HTTPException(400, f"Label ke-{i + 1}: {err}")
    total = sum(j["copies"] for j in jobs)
    if total > 5000:
        raise HTTPException(400, f"Terlalu banyak label sekaligus ({total}); maksimal 5000")
    return label_template.build_labels_zpl(jobs, req.speed, req.darkness, req.method), total


@app.post("/api/zpl/labels", dependencies=[Depends(current_user)])
def zpl_labels(req: LabelsJob):
    zpl, total = labels_zpl(req)
    return {"zpl": zpl, "labels": total, "rows": (total + 1) // 2, "bytes": len(zpl)}


@app.post("/api/print-labels", dependencies=[Depends(current_user)])
def print_labels(req: PrintLabelsRequest):
    zpl, total = labels_zpl(req)
    send_or_500(req.printer, zpl)
    return {"status": "sent", "labels": total, "rows": (total + 1) // 2, "bytes": len(zpl)}


# ---------------------------------------------------------------------------
# Frontend hasil build (npm run build) disajikan langsung oleh backend:
# cukup buka http://<IP server>:3100, tanpa `npm run dev`.
# Dipasang PALING AKHIR supaya semua /api/... dan /ws tetap didahulukan.
FRONTEND_DIR = Path(os.environ.get(
    "LABEL_FRONTEND_DIR",
    Path(__file__).resolve().parent.parent / "label-print-frontend" / "dist",
))


class Frontend(StaticFiles):
    """index.html jangan di-cache browser, supaya setelah build ulang cukup F5.
    File di assets/ namanya berisi hash (berubah tiap build), jadi aman di-cache."""

    async def get_response(self, path, scope):
        res = await super().get_response(path, scope)
        if res.media_type == "text/html":
            res.headers["Cache-Control"] = "no-cache"
        return res


if (FRONTEND_DIR / "index.html").is_file():
    app.mount("/", Frontend(directory=FRONTEND_DIR, html=True), name="frontend")
else:
    @app.get("/", include_in_schema=False)
    def frontend_missing():
        return PlainTextResponse(
            f"Frontend belum di-build ({FRONTEND_DIR}).\n"
            "Jalankan `npm run build` di label-print-frontend, lalu restart uvicorn.\n"
            "(Selama development tetap bisa pakai `npm run dev` → http://<IP>:5173)"
        )
