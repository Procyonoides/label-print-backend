@echo off
rem Jalankan backend Label Print (sekaligus menyajikan frontend hasil build).
rem Double-click file ini. Tutup jendela ini = server berhenti.
rem Buka dari PC mana saja: http://<IP PC ini>:3100
title Label Print server (port 3100)
cd /d "%~dp0"
if not exist venv\Scripts\python.exe (
  echo venv tidak ditemukan di %~dp0venv
  pause
  exit /b 1
)
venv\Scripts\python.exe -m uvicorn main:app --host 0.0.0.0 --port 3100
echo.
echo Server berhenti. Tekan tombol apa saja untuk menutup.
pause > nul
