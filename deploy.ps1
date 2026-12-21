# Kirim versi terbaru Label Print dari PC developer ke PC server (tanpa git di server).
#
# Pemakaian (PowerShell, dari folder label-print-backend):
#   .\deploy.ps1 -Target \\PC-SERVER\label-print     pertama kali: alamat folder server (diingat di .deploy-target)
#   .\deploy.ps1                                      berikutnya: build frontend + salin yang berubah
#   .\deploy.ps1 -NoBuild                             tanpa npm run build (frontend tidak berubah)
#   .\deploy.ps1 -Restart                             paksa server restart walau tidak ada file Python yang berubah
#   .\deploy.ps1 -WithData                            HANYA saat pindah server pertama kali: ikut salin data\ (database)
#
# Folder tujuan berisi label-print-backend\ dan label-print-frontend\dist\ (sama seperti di sini).
# Yang TIDAK PERNAH disalin: venv\ (dibuat di server), data\ (database asli ada di server!), build\,
# __pycache__\, log, .env. Hanya file yang berubah yang disalin (robocopy).
# File backend berubah -> data\restart.flag ditulis -> server (server.py) restart sendiri dalam +-3 detik.
param(
    [string]$Target = '',
    [switch]$NoBuild,
    [switch]$Restart,
    [switch]$WithData
)

$Backend = $PSScriptRoot
$Frontend = Join-Path (Split-Path $Backend -Parent) 'label-print-frontend'
$TargetFile = Join-Path $Backend '.deploy-target'

function Fail($msg) {
    Write-Host $msg -ForegroundColor Red
    exit 1
}

# ---- tujuan ----
if ($Target -eq '') {
    if (Test-Path $TargetFile) { $Target = (Get-Content $TargetFile -Raw).Trim() }
}
if ($Target -eq '') {
    Fail 'Tujuan belum diisi. Contoh: .\deploy.ps1 -Target \\PC-SERVER\label-print'
}
if (-not (Test-Path $Target)) {
    Fail "Folder tujuan tidak bisa dibuka: $Target`n(server menyala? folder sudah di-share dengan izin tulis?)"
}
Set-Content -Path $TargetFile -Value $Target -Encoding ASCII
$TBackend = Join-Path $Target 'label-print-backend'
$TFrontend = Join-Path $Target 'label-print-frontend'
Write-Host "Tujuan: $Target" -ForegroundColor Cyan

# ---- 1. build frontend ----
if (-not $NoBuild) {
    Write-Host ''
    Write-Host '1. npm run build (frontend)' -ForegroundColor Cyan
    Push-Location $Frontend
    & npm run build
    $code = $LASTEXITCODE
    Pop-Location
    if ($code -ne 0) { Fail "Build frontend GAGAL (kode $code). Tidak ada yang disalin." }
}
if (-not (Test-Path (Join-Path $Frontend 'dist\index.html'))) { Fail 'label-print-frontend\dist belum ada: jalankan tanpa -NoBuild.' }

# ---- 2. salin backend (hanya yang berubah; venv/data/build TIDAK ikut) ----
Write-Host ''
Write-Host '2. Salin backend' -ForegroundColor Cyan
$log = Join-Path $env:TEMP 'label-print-deploy.log'
& robocopy $Backend $TBackend /E /XD venv .venv data build __pycache__ .git .vscode /XF *.log *.pyc .env .env.* .deploy-target /XX /R:2 /W:2 /NP /NDL /NJH /NJS /LOG:$log
$rc = $LASTEXITCODE
if ($rc -ge 8) { Fail "Salin backend GAGAL (robocopy $rc). Lihat $log" }
$copied = @(Get-Content $log | Where-Object { $_ -match '\S' } | ForEach-Object { ($_ -split "`t")[-1].Trim() } | Where-Object { $_ -ne '' })
$changedPy = @($copied | Where-Object { $_ -match '\.(py|txt)$' })
if ($copied.Count -eq 0) { Write-Host '   tidak ada file backend yang berubah' }
else { $copied | ForEach-Object { Write-Host "   $_" } }

# ---- 3. salin hasil build frontend (dist dicerminkan: file lama yang tidak dipakai lagi dihapus) ----
Write-Host ''
Write-Host '3. Salin frontend (dist)' -ForegroundColor Cyan
& robocopy (Join-Path $Frontend 'dist') (Join-Path $TFrontend 'dist') /MIR /R:2 /W:2 /NP /NDL /NJH /NJS /LOG:$log
$rc = $LASTEXITCODE
if ($rc -ge 8) { Fail "Salin frontend GAGAL (robocopy $rc). Lihat $log" }
$nf = @(Get-Content $log | Where-Object { $_ -match '\S' }).Count
Write-Host "   $nf file berubah (pengguna cukup F5)"

# ---- 4. data (database) hanya saat pindah pertama kali ----
$TData = Join-Path $TBackend 'data'
if ($WithData) {
    Write-Host ''
    Write-Host '4. Salin data (database)' -ForegroundColor Cyan
    Write-Host '   (hentikan dulu server di PC ini supaya database tidak sedang ditulis saat disalin)'
    if (Test-Path (Join-Path $TData 'label.db')) {
        Fail "Server SUDAH punya database ($TData\label.db). Tidak ditimpa. Pindahkan/hapus manual dulu kalau memang mau diganti."
    }
    & robocopy (Join-Path $Backend 'data') $TData /E /XD import-tmp logs backups /XF server.pid restart.flag requirements.sha256 /R:2 /W:2 /NP /NDL /NJH /NJS
    if ($LASTEXITCODE -ge 8) { Fail "Salin data GAGAL (robocopy $LASTEXITCODE)" }
    Write-Host '   database disalin (folder backups tidak ikut: besar; salin manual kalau perlu)'
}

# ---- 5. restart server ----
Write-Host ''
if (-not (Test-Path (Join-Path $TBackend 'venv\Scripts\python.exe'))) {
    Write-Host 'Server belum punya venv. Sekali saja, di PC server (folder label-print-backend):' -ForegroundColor Yellow
    Write-Host '   py -3.11 -m venv venv'
    Write-Host '   venv\Scripts\python -m pip install -r requirements.txt'
    Write-Host '   lalu double-click server_menu.bat -> 4'
}
elseif ($changedPy.Count -gt 0 -or $Restart) {
    if (-not (Test-Path $TData)) { New-Item -ItemType Directory -Path $TData | Out-Null }
    $note = "deploy $(Get-Date -Format 'yyyy-MM-dd HH:mm') dari $env:COMPUTERNAME, $($changedPy.Count) file backend"
    Set-Content -Path (Join-Path $TData 'restart.flag') -Value $note -Encoding ASCII
    Write-Host 'Server akan restart sendiri dalam +-3 detik (kalau jalan lewat server_menu.bat).' -ForegroundColor Green
    Write-Host 'Server di terminal / start_server.bat: restart manual (Ctrl+C lalu jalankan lagi).'
}
else {
    Write-Host 'Backend tidak berubah: server tidak perlu restart.' -ForegroundColor Green
}
Write-Host ''
Write-Host 'Selesai.' -ForegroundColor Green
