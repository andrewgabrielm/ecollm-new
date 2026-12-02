# Start the ecolm backend and UI on Windows, each in its own window.
#   start.cmd            real Ollama models
#   start.cmd -Mock      synthetic mock models (no Ollama needed)
# Stop with stop.cmd, or Ctrl+C in each window. Closing a window with the X
# can leave a stale lock; this script clears it only when nothing is running.
param([switch]$Mock)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

function Test-Port([int]$port) {
    [bool](Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue)
}

if (Test-Port 8000) { Write-Host "Port 8000 is already in use - is ecolm already running? Run stop.cmd first." -ForegroundColor Yellow; exit 1 }
if (Test-Port 5173) { Write-Host "Port 5173 is already in use - is the UI already running? Run stop.cmd first." -ForegroundColor Yellow; exit 1 }

# Nothing is listening, so any lock or bridge file is left over from a crash.
foreach ($stale in "var\runtime.lock", "var\ui\bridge.port", "var\ui\bridge.sock") {
    if (Test-Path $stale) { Remove-Item $stale -Force; Write-Host "Cleared stale $stale" }
}

# Resolve the interpreter here and pass its full path: the new windows run
# with -NoProfile, because a profile (e.g. conda init) can swap "python" for an
# install that lacks the app's dependencies.
$python = if (Test-Path ".venv\Scripts\python.exe") { (Resolve-Path ".venv\Scripts\python.exe").Path } else { (Get-Command python -ErrorAction Stop).Source }
& $python -c "import fastapi, uvicorn" 2>$null
if ($LASTEXITCODE -ne 0) { Write-Host "$python is missing the app's dependencies (fastapi/uvicorn)." -ForegroundColor Red; exit 1 }
$mockMode = if ($Mock) { "1" } else { "0" }

if (-not $Mock) {
    try { Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/version" -TimeoutSec 3 | Out-Null }
    catch {
        Write-Host "Ollama is not responding - starting it..." -ForegroundColor Yellow
        Start-Process -FilePath "ollama" -ArgumentList "serve" -WindowStyle Minimized
        Start-Sleep -Seconds 3
    }
}

Write-Host "Starting backend ($(if ($Mock) {'mock models'} else {'real Ollama models'}))..."
$backendCmd = "`$host.UI.RawUI.WindowTitle='ecolm backend'; `$env:PYTHONPATH='$root'; `$env:MOCK_MODE='$mockMode'; & '$python' -m backend.api.server --ui"
Start-Process powershell -ArgumentList "-NoExit", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", $backendCmd -WorkingDirectory $root

# The UI reads the backend's bridge token at startup, so wait for the backend.
$deadline = (Get-Date).AddSeconds(120)
do {
    Start-Sleep -Seconds 2
    $ready = $false
    try { $ready = (Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/health" -TimeoutSec 3) -and (Test-Path "var\ui\bridge.port") } catch {}
} until ($ready -or (Get-Date) -gt $deadline)
if (-not $ready) { Write-Host "Backend did not start within 2 minutes - check the 'ecolm backend' window." -ForegroundColor Red; exit 1 }

$health = Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/health"
Write-Host "Backend up: mode=$($health.mode), local models=$($health.eligible_local_models)" -ForegroundColor Green
if ($health.notice) { Write-Host "Note: $($health.notice)" -ForegroundColor Yellow }

Write-Host "Starting UI..."
$uiCmd = "`$host.UI.RawUI.WindowTitle='ecolm UI'; npm run dev"
Start-Process powershell -ArgumentList "-NoExit", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", $uiCmd -WorkingDirectory (Join-Path $root "frontend")

$deadline = (Get-Date).AddSeconds(60)
do {
    Start-Sleep -Seconds 1
    $up = $false
    try { $up = (Invoke-WebRequest -Uri "http://127.0.0.1:5173/" -UseBasicParsing -TimeoutSec 3).StatusCode -eq 200 } catch {}
} until ($up -or (Get-Date) -gt $deadline)

if ($up) {
    Write-Host "Ready: http://127.0.0.1:5173" -ForegroundColor Green
    Start-Process "http://127.0.0.1:5173"
} else {
    Write-Host "UI did not start - check the 'ecolm UI' window." -ForegroundColor Red
}
