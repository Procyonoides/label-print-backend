"""Print agent: program kecil yang jalan di tiap PC yang punya printer.

Tugasnya cuma 2:
  GET  /printers  → daftar printer di PC ini
  POST /print     → kirim ZPL (dibuat server pusat) ke printer di PC ini

Tidak ada database & login di sini. Browser di PC ini yang memanggilnya
(http://127.0.0.1:3101), setelah mengambil ZPL dari server pusat.

Menjalankan saat development (venv aktif, di folder label-print-backend):
    python agent.py
Swagger: http://127.0.0.1:3101/docs

Sebagai exe (.\build_agent.ps1 → dist\LabelPrintAgent.exe, tanpa jendela):
    LabelPrintAgent.exe              jalankan + daftarkan jalan otomatis saat login Windows
    LabelPrintAgent.exe --stop       hentikan agent yang sedang jalan (mis. sebelum ganti exe baru)
    LabelPrintAgent.exe --uninstall  hentikan + hapus dari jalan otomatis
Log: %LOCALAPPDATA%\\LabelPrintAgent\\agent.log
"""
import ctypes
import json
import os
import socket
import subprocess
import sys
import threading
import urllib.request
import winreg
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

import printing

AGENT_VERSION = "0.2.0"
HOST = "127.0.0.1"   # hanya bisa dipanggil dari PC ini sendiri, bukan dari PC lain di jaringan
PORT = int(os.environ.get("LABEL_AGENT_PORT", "3101"))   # port lain hanya untuk tes

FROZEN = getattr(sys, "frozen", False)   # True = jalan sebagai exe hasil PyInstaller
APP_NAME = "LabelPrintAgent"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"   # program yang jalan saat user login
# Khusus tes: nama lain di registry & tanpa kotak pesan (supaya tes tidak mengubah pengaturan PC asli)
RUN_NAME = os.environ.get("LABEL_AGENT_RUN_NAME", APP_NAME)
QUIET = os.environ.get("LABEL_AGENT_QUIET") == "1"
LOG_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home())) / APP_NAME

app = FastAPI(title="Label Print Agent", version=AGENT_VERSION)

# Halaman aplikasi dibuka dari server pusat (mis. http://192.168.5.117:5173) lalu memanggil agent
# di localhost → perlu izin CORS. Hanya alamat jaringan lokal yang diizinkan (IP privat atau nama
# komputer tanpa titik), supaya situs internet tidak bisa menyuruh agent mencetak.
# Catatan: FastAPI hanya membaca body JSON kalau Content-Type application/json, jadi browser
# selalu mengirim "preflight" dulu dan permintaan dari situs lain ditolak di situ.
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=(
        r"^https?://("
        r"[A-Za-z0-9-]+"                                  # localhost, nama komputer (anwar-barcode)
        r"|127\.\d+\.\d+\.\d+"
        r"|10\.\d+\.\d+\.\d+"
        r"|192\.168\.\d+\.\d+"
        r"|172\.(1[6-9]|2\d|3[01])\.\d+\.\d+"
        r")(:\d+)?$"
    ),
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
    # Chrome: halaman dari IP jaringan yang memanggil localhost harus diizinkan lewat header
    # Access-Control-Allow-Private-Network (Private Network Access)
    allow_private_network=True,
)


@app.get("/health")
def health():
    """Dipakai frontend untuk tahu apakah agent jalan di PC ini."""
    return {"status": "ok", "agent": "label-print", "version": AGENT_VERSION, "computer": socket.gethostname()}


@app.get("/printers")
def get_printers():
    return {"computer": socket.gethostname(), "printers": printing.list_printers()}


class PrintRequest(BaseModel):
    printer: str = Field(min_length=1)
    zpl: str = Field(min_length=1)


@app.post("/print")
def print_zpl(req: PrintRequest):
    if req.printer not in printing.list_printers():
        raise HTTPException(404, f"Printer {req.printer!r} tidak ada di PC {socket.gethostname()}")
    data = req.zpl.encode("utf-8")
    try:
        printing.send_raw(req.printer, data)
    except Exception as e:
        raise HTTPException(500, f"Gagal kirim ke printer {req.printer!r}: {e}")
    return {"status": "sent", "bytes": len(data)}


# ---------- Menjalankan sebagai exe ----------

def message(text: str, error: bool = False):
    """Kotak pesan Windows (exe tanpa jendela tidak punya tempat lain untuk memberi tahu user)."""
    if QUIET:
        print(f"[pesan] {text}")
        return
    ctypes.windll.user32.MessageBoxW(0, text, "Label Print Agent", 0x10 if error else 0x40)


def setup_log() -> Path | None:
    """Exe tanpa konsol tidak punya stdout/stderr → tulis log ke file (dipotong kalau > 1 MB)."""
    if sys.stdout is not None and sys.stderr is not None:
        return None
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    path = LOG_DIR / "agent.log"
    if path.exists() and path.stat().st_size > 1_000_000:
        path.replace(path.with_name("agent.old.log"))
    sys.stdout = sys.stderr = open(path, "a", encoding="utf-8", buffering=1)
    return path


def running_agent() -> dict | None:
    """Agent (ini atau versi lain) yang sudah jalan di port ini, atau None."""
    try:
        with urllib.request.urlopen(f"http://{HOST}:{PORT}/health", timeout=2) as r:
            data = json.loads(r.read())
            return data if data.get("agent") == "label-print" else None
    except Exception:
        return None


def port_busy() -> bool:
    with socket.socket() as s:
        return s.connect_ex((HOST, PORT)) == 0


def set_autostart(on: bool):
    """Daftarkan / hapus exe ini dari program yang jalan otomatis saat user login (registry HKCU, tanpa admin)."""
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if on:
            winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, f'"{sys.executable}" --autostart')
        else:
            try:
                winreg.DeleteValue(key, RUN_NAME)
            except FileNotFoundError:
                pass


def stop_others() -> bool:
    """Hentikan LabelPrintAgent.exe lain (exe onefile = 2 proses: pembuka + isinya, keduanya bukan kita)."""
    exe = Path(sys.executable).name
    r = subprocess.run(
        ["taskkill", "/F", "/IM", exe, "/FI", f"PID ne {os.getpid()}", "/FI", f"PID ne {os.getppid()}"],
        capture_output=True, text=True, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    return "SUCCESS" in r.stdout.upper()


def main():
    args = sys.argv[1:]
    log = setup_log()

    if "--stop" in args or "--uninstall" in args:
        if not FROZEN:
            # python agent.py: nama programnya python.exe → taskkill akan mematikan SEMUA Python (uvicorn juga)
            print("--stop / --uninstall hanya untuk LabelPrintAgent.exe. Di sini cukup Ctrl+C.")
            return
        stopped = stop_others()
        if "--uninstall" in args:
            set_autostart(False)
            message(("Agent dihentikan. " if stopped else "") + "Tidak jalan otomatis lagi saat Windows nyala.")
        else:
            message("Agent dihentikan." if stopped else "Agent tidak sedang jalan.")
        return

    other = running_agent()
    if other:
        # sudah jalan (mis. exe diklik lagi) → jangan jalan dobel
        if "--autostart" not in args:
            message(f"Agent sudah jalan di PC ini (versi {other.get('version')}).")
        return
    if port_busy():
        message(f"Port {PORT} sedang dipakai program lain, agent tidak bisa jalan.", error=True)
        return

    computer = socket.gethostname()
    print(f"Label Print Agent {AGENT_VERSION} di http://{HOST}:{PORT}  (PC: {computer})", flush=True)
    if FROZEN:
        set_autostart(True)   # exe dipindah ke folder lain → cukup dijalankan sekali lagi dari tempat baru
        if "--autostart" not in args:
            # dijalankan manual (double-click): beri tahu, tanpa menahan agent (kotak pesan di thread lain)
            info = (
                f"Agent jalan di latar belakang (PC: {computer}).\n\n"
                "Otomatis jalan setiap Windows nyala.\n"
                f"Log: {log or 'konsol'}\n\n"
                "Untuk menghentikan: LabelPrintAgent.exe --stop\n"
                "Untuk mencabut: LabelPrintAgent.exe --uninstall"
            )
            threading.Thread(target=message, args=(info,), daemon=True).start()
    uvicorn.run(app, host=HOST, port=PORT)


if __name__ == "__main__":
    main()
