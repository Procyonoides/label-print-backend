@echo off
rem Menu server Label Print: jalankan di latar belakang (tanpa jendela), hentikan, restart,
rem jalan otomatis saat Windows nyala. Double-click file ini. Detail: server.py
title Label Print - menu server
cd /d "%~dp0"
if not exist venv\Scripts\python.exe (
  echo venv tidak ditemukan di %~dp0venv
  pause
  exit /b 1
)
:menu
echo.
echo ===== Label Print server (port 3100) =====
venv\Scripts\python.exe server.py --status
echo.
echo  1. Jalankan (latar belakang, tanpa jendela)
echo  2. Hentikan
echo  3. Restart (setelah update backend)
echo  4. Jalan otomatis saat Windows nyala: AKTIFKAN (+ jalankan sekarang)
echo  5. Jalan otomatis: MATIKAN (+ hentikan)
echo  6. Buka log
echo  0. Keluar
echo.
choice /c 1234560 /n /m "Pilih [1-6, 0]: "
if errorlevel 7 exit /b 0
if errorlevel 6 (start "" notepad "%~dp0data\logs\server.log" & goto menu)
if errorlevel 5 (venv\Scripts\python.exe server.py --uninstall & goto menu)
if errorlevel 4 (venv\Scripts\python.exe server.py --install & goto menu)
if errorlevel 3 (venv\Scripts\python.exe server.py --restart & goto menu)
if errorlevel 2 (venv\Scripts\python.exe server.py --stop & goto menu)
if errorlevel 1 (venv\Scripts\python.exe server.py --start & goto menu)
goto menu
