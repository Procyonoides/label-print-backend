"""Menjalankan backend Label Print di latar belakang (tanpa jendela) + jalan otomatis saat Windows nyala.

Paling mudah: double-click server_menu.bat (menu angka). Atau dari folder label-print-backend:
    venv\\Scripts\\python server.py --start       jalankan di latar belakang (tanpa jendela)
    venv\\Scripts\\python server.py --stop        hentikan
    venv\\Scripts\\python server.py --restart     hentikan lalu jalankan lagi (setelah update backend)
    venv\\Scripts\\python server.py --install     jalan otomatis setiap login Windows + jalankan sekarang
    venv\\Scripts\\python server.py --uninstall   hentikan + tidak jalan otomatis lagi
    venv\\Scripts\\python server.py --status      sedang jalan atau tidak, alamat, lokasi log

Server = uvicorn main:app --host 0.0.0.0 --port 3100 (sama dengan start_server.bat), tapi lewat
pythonw.exe (tanpa jendela). Log: data\\logs\\server.log. PID: data\\server.pid.

RESTART OTOMATIS SETELAH DEPLOY: server memeriksa data\\restart.flag tiap 3 detik. deploy.ps1 (di PC
developer) menulis file itu setelah menyalin file backend baru → server restart sendiri. Saat mulai,
requirements.txt dibandingkan dengan data\\requirements.sha256: berubah → pip install dulu (butuh internet).

Jalan otomatis memakai registry HKCU\\...\\Run (tanpa hak admin), sama seperti print agent: server
jalan saat user LOGIN ke Windows (bukan sebelum login). Sengaja begitu: daftar printer & printer
share (\\\\anwar-barcode\\...) adalah milik akun Windows yang login.
"""
import ctypes
import json
import os
import subprocess
import sys
import time
import urllib.request
import winreg
from pathlib import Path

BASE = Path(__file__).resolve().parent
PORT = int(os.environ.get("LABEL_SERVER_PORT", "3100"))   # port lain hanya untuk tes
HOST = "0.0.0.0"   # bisa dibuka dari PC lain di jaringan
# lokasi data sama dengan db.py (LABEL_DB untuk tes) → log & pid ikut DB tes, bukan DB asli
DATA_DIR = Path(os.environ.get("LABEL_DB", BASE / "data" / "label.db")).resolve().parent
LOG_DIR = DATA_DIR / "logs"
PID_FILE = DATA_DIR / "server.pid"
RESTART_FLAG = DATA_DIR / "restart.flag"        # ditulis deploy.ps1 → server restart sendiri
REQ_HASH = DATA_DIR / "requirements.sha256"     # requirements.txt terakhir yang sudah di-pip install
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = os.environ.get("LABEL_SERVER_RUN_NAME", "LabelPrintServer")   # nama lain hanya untuk tes
QUIET = os.environ.get("LABEL_SERVER_QUIET") == "1"   # tes: tanpa kotak pesan
PYTHONW = Path(sys.executable).with_name("pythonw.exe")
PYTHON = Path(sys.executable).with_name("python.exe")
NO_WINDOW = subprocess.CREATE_NO_WINDOW
LOG_ONLY = False   # True = proses tanpa layar (restart otomatis): pesan hanya ke log, tanpa kotak pesan


def say(text: str, error: bool = False):
    """Dari terminal/menu → tulis di layar. Tanpa jendela (pythonw) → kotak pesan Windows."""
    if LOG_ONLY:
        print(("[GAGAL] " if error else "") + text, flush=True)
    elif sys.stdout is not None and not QUIET:
        print(text)
    elif QUIET:
        print(("[GAGAL] " if error else "") + text, file=sys.stderr or sys.stdout)
    else:
        ctypes.windll.user32.MessageBoxW(0, text, "Label Print Server", 0x10 if error else 0x40)


def health() -> bool:
    """Backend Label Print (dari mana pun: tersembunyi, terminal, start_server.bat) menjawab di port ini?"""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/health", timeout=2) as r:
            return json.loads(r.read()).get("status") == "ok"
    except Exception:
        return False


def port_busy() -> bool:
    import socket
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", PORT)) == 0


def read_pid() -> int | None:
    try:
        return int(PID_FILE.read_text().strip())
    except (OSError, ValueError):
        return None


def our_process(pid: int) -> bool:
    """PID ini masih server.py kita? (PID bisa dipakai ulang program lain setelah server mati)"""
    r = subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         f"(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').CommandLine"],
        capture_output=True, text=True, creationflags=NO_WINDOW,
    )
    cmd = r.stdout.lower()
    return "server.py" in cmd and ("--run" in cmd or "--autostart" in cmd)


def hidden_pid() -> int | None:
    """PID server tersembunyi yang sedang jalan, atau None."""
    pid = read_pid()
    return pid if pid and our_process(pid) else None


def addresses() -> str:
    import socket
    ips = sorted({i[4][0] for i in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)})
    return "\n".join(f"  http://{ip}:{PORT}" for ip in ["127.0.0.1", *ips])


def start() -> bool:
    if health():
        pid = hidden_pid()
        say(f"Server sudah jalan{' di latar belakang' if pid else ' (di terminal / start_server.bat)'}.\n{addresses()}")
        return True
    if port_busy():
        say(f"Port {PORT} dipakai program lain, server tidak bisa jalan.", error=True)
        return False
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    # pythonw = tanpa jendela; proses lepas dari menu/terminal (menutup menu tidak menghentikan server)
    subprocess.Popen(
        [str(PYTHONW), str(BASE / "server.py"), "--run"],
        cwd=BASE, close_fds=True,
        creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | NO_WINDOW,
    )
    for _ in range(60):   # tunggu siap (biasanya ±3 detik)
        time.sleep(0.5)
        if health():
            say(f"Server jalan di latar belakang. Buka dari PC mana saja:\n{addresses()}\nLog: {LOG_DIR / 'server.log'}")
            return True
    say(f"Server tidak menjawab setelah 30 detik. Cek log: {LOG_DIR / 'server.log'}", error=True)
    return False


def stop(quiet_if_none: bool = False) -> bool:
    pid = hidden_pid()
    if not pid:
        if not quiet_if_none:
            if health():
                say("Server tersembunyi tidak jalan, tapi ada server di terminal / start_server.bat: "
                    "hentikan di jendelanya (Ctrl+C).")
            else:
                say("Server tidak sedang jalan.")
        return False
    # tanpa /T: proses pembantu restart otomatis adalah "anak" server dan tidak boleh ikut mati
    subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, creationflags=NO_WINDOW)
    for _ in range(20):   # tunggu port lepas
        if not port_busy():
            break
        time.sleep(0.25)
    PID_FILE.unlink(missing_ok=True)
    if not quiet_if_none:
        say("Server dihentikan.")
    return True


def set_autostart(on: bool):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if on:
            winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, f'"{PYTHONW}" "{BASE / "server.py"}" --autostart')
        else:
            try:
                winreg.DeleteValue(key, RUN_NAME)
            except FileNotFoundError:
                pass


def autostart_on() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.QueryValueEx(key, RUN_NAME)
            return True
    except FileNotFoundError:
        return False


def log_to_file():
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log = LOG_DIR / "server.log"
    if log.exists() and log.stat().st_size > 5_000_000:
        log.replace(log.with_name("server.old.log"))
    sys.stdout = sys.stderr = open(log, "a", encoding="utf-8", buffering=1)


def ensure_requirements():
    """requirements.txt berubah sejak pip install terakhir (paket baru dari deploy) → pip install dulu."""
    import hashlib
    req = BASE / "requirements.txt"
    if not req.exists():
        return
    digest = hashlib.sha256(req.read_bytes()).hexdigest()
    try:
        old = REQ_HASH.read_text().strip()
    except OSError:
        REQ_HASH.write_text(digest)   # pertama kali: anggap sudah terpasang (venv dibuat dari file ini)
        return
    if old == digest:
        return
    print("requirements.txt berubah → pip install -r requirements.txt …", flush=True)
    r = subprocess.run([str(PYTHON), "-m", "pip", "install", "-r", str(req), "--disable-pip-version-check"],
                       capture_output=True, text=True, creationflags=NO_WINDOW)
    print(r.stdout[-3000:], r.stderr[-3000:], flush=True)
    if r.returncode == 0:
        REQ_HASH.write_text(digest)
    else:
        print("[GAGAL] pip install gagal (internet?). Server tetap dijalankan; jalankan pip install manual.", flush=True)


def watch_restart():
    """Tunggu data\\restart.flag (dari deploy.ps1) → jalankan pembantu yang menghentikan & menjalankan ulang server."""
    while True:
        time.sleep(3)
        if not RESTART_FLAG.exists():
            continue
        try:
            note = RESTART_FLAG.read_text(encoding="utf-8").strip()
            RESTART_FLAG.unlink()
        except OSError:
            continue   # masih ditulis / terkunci → coba lagi 3 detik lagi
        print(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} kiriman baru ({note}) → restart otomatis =====", flush=True)
        subprocess.Popen([str(PYTHONW), str(BASE / "server.py"), "--restart", "--log-only"], cwd=BASE, close_fds=True,
                         creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | NO_WINDOW)
        return


def run():
    """Isi proses tersembunyi: uvicorn di proses ini, log ke file (dipotong kalau > 5 MB)."""
    log_to_file()
    print(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} server mulai (PID {os.getpid()}, port {PORT}) =====")
    PID_FILE.write_text(str(os.getpid()))
    RESTART_FLAG.unlink(missing_ok=True)   # kiriman saat server mati: tidak perlu restart lagi
    ensure_requirements()
    os.chdir(BASE)
    sys.path.insert(0, str(BASE))
    import threading
    import uvicorn
    threading.Thread(target=watch_restart, daemon=True).start()
    try:
        uvicorn.run("main:app", host=HOST, port=PORT)
    finally:
        if read_pid() == os.getpid():
            PID_FILE.unlink(missing_ok=True)


def main():
    global LOG_ONLY
    args = set(sys.argv[1:])
    if "--log-only" in args:   # pembantu restart otomatis (tanpa layar): pesan ke log server
        LOG_ONLY = True
        log_to_file()
    if "--run" in args:
        return run()
    if "--autostart" in args:   # dari registry saat login (pythonw): diam saja kalau sudah jalan
        if not port_busy():
            return run()
        return
    if "--stop" in args:
        return stop()
    if "--restart" in args:
        stop(quiet_if_none=True)
        return start()
    if "--install" in args:
        set_autostart(True)
        ok = start()
        say("Jalan otomatis: AKTIF (setiap login Windows)." if ok else "Jalan otomatis sudah AKTIF, tapi server gagal jalan sekarang.")
        return
    if "--uninstall" in args:
        stop(quiet_if_none=True)
        set_autostart(False)
        say("Server dihentikan. Jalan otomatis: MATI.")
        return
    if "--start" in args:
        return start()
    # --status (default)
    pid = hidden_pid()
    state = ("jalan di latar belakang" if pid else "jalan (terminal / start_server.bat)") if health() else "TIDAK jalan"
    say(f"Server: {state}\nJalan otomatis saat login Windows: {'AKTIF' if autostart_on() else 'mati'}\n"
        f"Alamat:\n{addresses()}\nLog: {LOG_DIR / 'server.log'}")


if __name__ == "__main__":
    main()
