# Stop the ecolm backend and UI started by start.cmd, then clear their lock files.
# Only stops processes that are recognisably ecolm's; Ollama is left running.
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$stopped = 0
foreach ($port in 8000, 5173) {
    foreach ($conn in Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue) {
        $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$($conn.OwningProcess)"
        if ($proc.CommandLine -like "*backend.api.server*" -or $proc.CommandLine -like "*vite*") {
            Stop-Process -Id $conn.OwningProcess -Force
            Write-Host "Stopped $($proc.Name) on port $port"
            $stopped++
        } else {
            Write-Host "Port $port is held by $($proc.Name), which is not ecolm - leaving it alone." -ForegroundColor Yellow
        }
    }
}
Start-Sleep -Seconds 1
if (-not (Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue)) {
    foreach ($stale in "var\runtime.lock", "var\ui\bridge.port", "var\ui\bridge.sock") {
        if (Test-Path $stale) { Remove-Item $stale -Force }
    }
}
if ($stopped -eq 0) { Write-Host "Nothing was running." } else { Write-Host "Stopped. You can close the ecolm windows." -ForegroundColor Green }
