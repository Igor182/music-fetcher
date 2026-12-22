# Script para gerar o executavel nativo Windows MusicFetcher.exe (pywebview + FastAPI)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$Python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
$PyInstaller = Join-Path $PSScriptRoot ".venv\Scripts\pyinstaller.exe"

if (-not (Test-Path $PyInstaller)) {
    Write-Host "[ERRO] PyInstaller nao encontrado na .venv. Execute: .\.venv\Scripts\pip.exe install pyinstaller" -ForegroundColor Red
    exit 1
}

Write-Host "[1/2] Gerando icone personalizado em assets\app_icon.ico..."
& $Python (Join-Path $PSScriptRoot "generate_icon.py")

Write-Host "[2/2] Empacotando MusicFetcher.exe via PyInstaller..."
& $PyInstaller `
    --noconfirm `
    --clean `
    --noconsole `
    --onedir `
    --name "MusicFetcher" `
    --icon "assets\app_icon.ico" `
    --add-data "web;web" `
    --add-data "assets;assets" `
    --collect-all "webview" `
    --collect-all "pythonnet" `
    --collect-all "clr_loader" `
    --hidden-import "uvicorn.logging" `
    --hidden-import "uvicorn.loops" `
    --hidden-import "uvicorn.loops.auto" `
    --hidden-import "uvicorn.protocols" `
    --hidden-import "uvicorn.protocols.http" `
    --hidden-import "uvicorn.protocols.http.auto" `
    --hidden-import "uvicorn.protocols.http.h11_impl" `
    --hidden-import "uvicorn.protocols.websockets" `
    --hidden-import "uvicorn.protocols.websockets.auto" `
    --hidden-import "uvicorn.lifespan" `
    --hidden-import "uvicorn.lifespan.on" `
    --hidden-import "core.audio_cache" `
    --hidden-import "core.catalog" `
    --hidden-import "core.covers" `
    --hidden-import "core.playlists" `
    --hidden-import "core.downloader" `
    --hidden-import "core.maintenance" `
    --hidden-import "core.track_ops" `
    --hidden-import "core.jobs" `
    --hidden-import "genre_lookup" `
    "desktop_app.py"

Write-Host ""
Write-Host "[SUCESSO] Executavel gerado em: dist\MusicFetcher\MusicFetcher.exe" -ForegroundColor Green
