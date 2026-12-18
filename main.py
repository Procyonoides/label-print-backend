import asyncio
from contextlib import asynccontextmanager
from typing import Literal, Optional

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field
from fastapi.middleware.cors import CORSMiddleware
import win32print
from label_qc import DARKNESS_RANGE, SPEED_RANGE, build_zpl
import label_template
import label_ruler
from db import init_db
import api_templates
import api_data
import api_backup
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
    flags = win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
    printers = win32print.EnumPrinters(flags)
    return {"printers": [p[2] for p in printers]}

class PrintTestRequest(BaseModel):
    printer: str


def send_raw(printer_name: str, data: bytes):
    handle = win32print.OpenPrinter(printer_name)
    try:
        win32print.StartDocPrinter(handle, 1, ("Label", None, "RAW"))
        try:
            win32print.StartPagePrinter(handle)
            win32print.WritePrinter(handle, data)
            win32print.EndPagePrinter(handle)
        finally:
            win32print.EndDocPrinter(handle)
    finally:
        win32print.ClosePrinter(handle)


@app.post("/api/print-test", dependencies=[Depends(current_user)])
def print_test(req: PrintTestRequest):
    zpl = (
        "^XA"
        "^PW832"
        "^LH0,0"
        "^FO8,8^GB400,584,3^FS"
        "^FO424,8^GB400,584,3^FS"
        "^FO30,40^A0N,50,50^FDKIRI^FS"
        "^FO446,40^A0N,50,50^FDKANAN^FS"
        "^XZ"
    )
    try:
        send_raw(req.printer, zpl.encode("utf-8"))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Gagal kirim ke printer {req.printer!r}: {e}")
    return {"status": "sent"}


class PrintRulerRequest(BaseModel):
    printer: str
    method: Optional[Literal["T", "D"]] = None


@app.post("/api/print-ruler", dependencies=[Depends(current_user)])
def print_ruler(req: PrintRulerRequest):
    """Tes cetak penggaris (mm) untuk mengukur posisi label di kertas (kalibrasi)."""
    try:
        send_raw(req.printer, label_ruler.ruler_zpl(req.method).encode("utf-8"))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Gagal kirim ke printer {req.printer!r}: {e}")
    return {"status": "sent"}


class QcLabel(BaseModel):
    model: str
    color: str
    size: str
    prd: str
    item: str
    qty: int
    barcode: str
    copies: int = 1


class PrintQcRequest(BaseModel):
    printer: str
    labels: list[QcLabel]
    # None = ikuti pengaturan printer
    speed: Optional[int] = Field(default=None, ge=SPEED_RANGE[0], le=SPEED_RANGE[1])
    darkness: Optional[int] = Field(default=None, ge=DARKNESS_RANGE[0], le=DARKNESS_RANGE[1])
    method: Optional[Literal["T", "D"]] = None   # T = thermal transfer, D = direct thermal


@app.post("/api/print-qc", dependencies=[Depends(current_user)])
def print_qc(req: PrintQcRequest):
    labels = []
    for lb in req.labels:
        labels += [lb.model_dump()] * lb.copies   # ulangi sesuai copies
    zpl = build_zpl(labels, speed=req.speed, darkness=req.darkness, method=req.method)
    try:
        send_raw(req.printer, zpl.encode("utf-8"))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Gagal kirim ke printer {req.printer!r}: {e}")
    return {"status": "sent", "zpl": zpl}


# ---------- Label custom dari Designer ----------

class TemplateBarcode(BaseModel):
    x: int = Field(ge=0)
    y: int = Field(ge=0)
    height: int = Field(ge=1, le=600)
    module: int = Field(ge=1, le=10)
    data: str = Field(min_length=1, max_length=80)
    rotate: bool = False


class PrintTemplateRequest(BaseModel):
    printer: str
    copies: int = Field(ge=1, le=5000)
    width: int = Field(ge=8)               # ukuran gambar (dots), dibuat browser (lib/labelRaster.ts)
    height: int = Field(ge=8)
    bytesPerRow: int
    hex: str
    barcodes: list[TemplateBarcode] = []
    speed: Optional[int] = Field(default=None, ge=SPEED_RANGE[0], le=SPEED_RANGE[1])
    darkness: Optional[int] = Field(default=None, ge=DARKNESS_RANGE[0], le=DARKNESS_RANGE[1])
    method: Optional[Literal["T", "D"]] = None


@app.post("/api/print-template", dependencies=[Depends(current_user)])
def print_template(req: PrintTemplateRequest):
    """Print dari Designer: satu gambar label, copies label."""
    # label lebih besar dari label fisik (50 × 74 mm) akan terpotong / menimpa kolom sebelah
    err = label_template.check_job(req.model_dump())
    if err:
        raise HTTPException(400, err)
    zpl = label_template.build_template_zpl(req.model_dump(), req.copies, req.speed, req.darkness, req.method)
    try:
        send_raw(req.printer, zpl.encode("utf-8"))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Gagal kirim ke printer {req.printer!r}: {e}")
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


class PrintLabelsRequest(BaseModel):
    printer: str
    labels: list[LabelJob] = Field(min_length=1, max_length=2000)
    speed: Optional[int] = Field(default=None, ge=SPEED_RANGE[0], le=SPEED_RANGE[1])
    darkness: Optional[int] = Field(default=None, ge=DARKNESS_RANGE[0], le=DARKNESS_RANGE[1])
    method: Optional[Literal["T", "D"]] = None


@app.post("/api/print-labels", dependencies=[Depends(current_user)])
def print_labels(req: PrintLabelsRequest):
    """Print dari halaman Print dengan template Designer: tiap baris data = satu gambar label."""
    jobs = [lb.model_dump() for lb in req.labels]
    for i, job in enumerate(jobs):
        err = label_template.check_job(job)
        if err:
            raise HTTPException(400, f"Label ke-{i + 1}: {err}")
    total = sum(j["copies"] for j in jobs)
    if total > 5000:
        raise HTTPException(400, f"Terlalu banyak label sekaligus ({total}); maksimal 5000")
    zpl = label_template.build_labels_zpl(jobs, req.speed, req.darkness, req.method)
    try:
        send_raw(req.printer, zpl.encode("utf-8"))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Gagal kirim ke printer {req.printer!r}: {e}")
    return {"status": "sent", "labels": total, "rows": (total + 1) // 2, "bytes": len(zpl)}
