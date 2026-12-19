"""Akses printer Windows: daftar printer & kirim data RAW (ZPL).

Dipakai server (main.py) dan print agent (agent.py). Sengaja tidak meng-import
database/login, supaya agent bisa dibungkus jadi .exe kecil tanpa ikut membawa itu.
"""
import win32print


def list_printers() -> list[str]:
    """Nama semua printer di PC ini: printer lokal + printer share yang sudah ditambahkan."""
    flags = win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
    return [p[2] for p in win32print.EnumPrinters(flags)]


def send_raw(printer_name: str, data: bytes):
    """Kirim data apa adanya ke printer (datatype RAW = tidak diolah driver)."""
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
