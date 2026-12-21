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
    LabelPrintAgent.exe              pasang / update + jalankan + jalan otomatis saat login Windows
    LabelPrintAgent.exe --stop       hentikan agent yang sedang jalan
    LabelPrintAgent.exe --uninstall  hentikan + hapus dari jalan otomatis
Log: %LOCALAPPDATA%\\LabelPrintAgent\\agent.log

PASANG & UPDATE SENDIRI (0.3.0): exe selalu dipasang di %LOCALAPPDATA%\\Programs\\LabelPrintAgent\\.
Double-click exe dari tempat lain (mis. hasil download dari aplikasi: Pengaturan → Info → Download agent)
→ agent lama (versi berapa pun) dihentikan, exe ini menyalin dirinya ke folder itu, jalan otomatis
diarahkan ke sana, lalu dijalankan. Jadi update = download versi baru + double-click, tanpa --stop manual.
"""
import ctypes
import json
import os
import shutil
import time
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

AGENT_VERSION = "0.3.0"
HOST = "127.0.0.1"   # hanya bisa dipanggil dari PC ini sendiri, bukan dari PC lain di jaringan
PORT = int(os.environ.get("LABEL_AGENT_PORT", "3101"))   # port lain hanya untuk tes

FROZEN = getattr(sys, "frozen", False)   # True = jalan sebagai exe hasil PyInstaller
APP_NAME = "LabelPrintAgent"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"   # program yang jalan saat user login
# Khusus tes: nama lain di registry & tanpa kotak pesan (supaya tes tidak mengubah pengaturan PC asli)
RUN_NAME = os.environ.get("LABEL_AGENT_RUN_NAME", APP_NAME)
QUIET = os.environ.get("LABEL_AGENT_QUIET") == "1"
LOG_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home())) / APP_NAME
# tempat exe dipasang (tanpa hak admin); LABEL_AGENT_INSTALL_DIR hanya untuk tes
INSTALL_DIR = Path(os.environ.get("LABEL_AGENT_INSTALL_DIR",
                                  Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Programs" / APP_NAME))
INSTALLED_EXE = INSTALL_DIR / f"{APP_NAME}.exe"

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


def set_autostart(on: bool, exe: Path | None = None):
    """Daftarkan / hapus exe dari program yang jalan otomatis saat user login (registry HKCU, tanpa admin)."""
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if on:
            winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, f'"{exe or sys.executable}" --autostart')
        else:
            try:
                winreg.DeleteValue(key, RUN_NAME)
            except FileNotFoundError:
                pass


def stop_others(names: set[str] | None = None) -> bool:
    """Hentikan LabelPrintAgent.exe lain (exe onefile = 2 proses: pembuka + isinya, keduanya bukan kita)."""
    stopped = False
    for exe in names or {Path(sys.executable).name}:
        r = subprocess.run(
            ["taskkill", "/F", "/IM", exe, "/FI", f"PID ne {os.getpid()}", "/FI", f"PID ne {os.getppid()}"],
            capture_output=True, text=True, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        stopped |= "SUCCESS" in r.stdout.upper()
    return stopped


def same_file(a: Path, b: Path) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def install() -> None:
    """Dijalankan dari luar INSTALL_DIR: ganti agent lama dengan exe ini, lalu jalankan dari INSTALL_DIR."""
    old = running_agent()
    # agent lama bisa bernama LabelPrintAgent.exe (biasa) atau nama file download ini (mis. "LabelPrintAgent (1).exe")
    stop_others({f"{APP_NAME}.exe", Path(sys.executable).name})
    for _ in range(40):   # tunggu port & file exe lama lepas
        if not port_busy():
            break
        time.sleep(0.25)
    if port_busy():
        message(f"Agent lama tidak bisa dihentikan (port {PORT} masih dipakai). Hentikan lewat Task Manager "
                "(tab Details, semua LabelPrintAgent.exe), lalu double-click lagi.", error=True)
        return
    INSTALL_DIR.mkdir(parents=True, exist_ok=True)
    for i in range(40):
        try:
            shutil.copy2(sys.executable, INSTALLED_EXE)
            break
        except OSError as e:   # exe lama masih terkunci sebentar setelah prosesnya mati
            if i == 39:
                message(f"Gagal menyalin agent ke {INSTALLED_EXE}:\n{e}", error=True)
                return
            time.sleep(0.25)
    set_autostart(True, INSTALLED_EXE)
    prev = old.get("version") if old else ""
    # exe onefile menjalankan exe onefile lain: tanpa PYINSTALLER_RESET_ENVIRONMENT exe baru bisa memakai
    # folder sementara (_MEI…) milik proses ini, yang dihapus begitu proses ini selesai
    subprocess.Popen([str(INSTALLED_EXE), "--installed", prev or "-"], cwd=INSTALL_DIR, close_fds=True,
                     env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"},
                     creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW)
    print(f"Dipasang ke {INSTALLED_EXE} (sebelumnya: {prev or 'tidak jalan'})", flush=True)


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

    # exe dijalankan dari tempat lain (Downloads, flashdisk, folder lama) → pasang / update ke INSTALL_DIR
    if FROZEN and "--autostart" not in args and "--installed" not in args and not same_file(sys.executable, INSTALLED_EXE):
        return install()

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
        set_autostart(True)   # selalu menunjuk exe yang sedang jalan (= INSTALLED_EXE)
        if "--autostart" not in args:
            # dijalankan manual (double-click): beri tahu, tanpa menahan agent (kotak pesan di thread lain)
            prev = args[args.index("--installed") + 1] if "--installed" in args and len(args) > args.index("--installed") + 1 else "-"
            head = (f"Agent diperbarui: versi {prev} → {AGENT_VERSION}.\n\n" if prev not in ("-", AGENT_VERSION)
                    else f"Agent versi {AGENT_VERSION} terpasang.\n\n" if "--installed" in args else "")
            info = (
                head + f"Agent jalan di latar belakang (PC: {computer}).\n\n"
                "Otomatis jalan setiap Windows nyala.\n"
                f"Log: {log or 'konsol'}\n\n"
                "Untuk menghentikan: LabelPrintAgent.exe --stop\n"
                "Untuk mencabut: LabelPrintAgent.exe --uninstall"
            )
            threading.Thread(target=message, args=(info,), daemon=True).start()
    uvicorn.run(app, host=HOST, port=PORT)


if __name__ == "__main__":
    main()
