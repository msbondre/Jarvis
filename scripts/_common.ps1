# Shared helpers for the JARVIS scripts (dot-sourced; not meant to be run on its own).
$script:Root = Split-Path $PSScriptRoot -Parent
$script:Py   = Join-Path $Root "backend\.venv\Scripts\python.exe"
$script:PyW  = Join-Path $Root "backend\.venv\Scripts\pythonw.exe"

function Write-Step($msg) { Write-Host "`n== $msg" -ForegroundColor Cyan }
function Write-Ok($msg)   { Write-Host "   OK  $msg" -ForegroundColor Green }
function Write-Warn2($msg){ Write-Host " WARN  $msg" -ForegroundColor Yellow }
function Stop-Fail($msg)  { Write-Host "`nERROR: $msg" -ForegroundColor Red; exit 1 }

function Assert-Installed {
    if (-not (Test-Path $Py)) { Stop-Fail "JARVIS is not set up yet (no backend\.venv). Run:  scripts\setup.ps1" }
    & $Py -c "import fastapi, uvicorn, httpx" 2>$null
    if ($LASTEXITCODE -ne 0) { Stop-Fail "Python packages are missing or damaged. Run:  scripts\setup.ps1" }
}

function Test-JarvisRunning([int]$Port = 8000) {
    try { return (Invoke-WebRequest "http://127.0.0.1:$Port/api/ping" -UseBasicParsing -TimeoutSec 1).StatusCode -eq 200 } catch { return $false }
}

function Get-JarvisPort {
    if ($env:JARVIS_PORT) { return [int]$env:JARVIS_PORT }
    $envFile = Join-Path $Root ".env"
    if (Test-Path $envFile) {
        $m = Select-String -Path $envFile -Pattern '^\s*JARVIS_PORT\s*=\s*(\d+)' | Select-Object -First 1
        if ($m) { return [int]$m.Matches[0].Groups[1].Value }
    }
    return 8000
}
