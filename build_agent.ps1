# Bungkus agent.py jadi satu file dist\LabelPrintAgent.exe (PC lain tidak perlu install Python).
# Jalankan dari folder label-print-backend:   .\build_agent.ps1
# Butuh PyInstaller di venv (sekali saja):     venv\Scripts\python -m pip install pyinstaller
Set-Location $PSScriptRoot

# PyInstaller menulis log ke stderr; berhasil/gagal dilihat dari kode keluarnya ($LASTEXITCODE)
& venv\Scripts\pyinstaller.exe `
    --noconfirm `
    --onefile `
    --noconsole `
    --name LabelPrintAgent `
    --workpath build `
    --specpath build `
    agent.py

if ($LASTEXITCODE -ne 0) {
    Write-Host "Build GAGAL (kode $LASTEXITCODE)" -ForegroundColor Red
    exit $LASTEXITCODE
}
Write-Host ''
Write-Host 'Selesai:' (Resolve-Path dist\LabelPrintAgent.exe) -ForegroundColor Green
