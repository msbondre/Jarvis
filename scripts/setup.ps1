<#
.SYNOPSIS  One-time setup of JARVIS on Windows (safe to re-run).
.DESCRIPTION
  Creates backend\.venv, installs the Python packages, builds the web interface, then runs the health check.
  Needs internet for the package downloads. Nothing is installed outside this folder.
.PARAMETER Desktop       also install the native-window shell (pywebview)
.PARAMETER Dev           also install the test tools (pytest ...)
.PARAMETER Models        also download the speech, voice and wake-word models now (about 210 MB), so voice works offline
.PARAMETER SkipFrontend  don't build the web interface (use if it is already built and Node.js isn't installed)
#>
param([switch]$Desktop, [switch]$Dev, [switch]$Models, [switch]$SkipFrontend)
$ErrorActionPreference = "Stop"
. "$PSScriptRoot\_common.ps1"

Write-Step "Checking prerequisites"
$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) { Stop-Fail "Python was not found. Install Python 3.11 or newer from https://www.python.org/downloads/ (tick 'Add python.exe to PATH'), then re-run this script." }
$ver = (& python -c "import sys; print('%d.%d' % sys.version_info[:2])").Trim()
if ([version]$ver -lt [version]"3.11") { Stop-Fail "Python $ver found, but JARVIS needs 3.11 or newer. Install a newer Python from python.org." }
Write-Ok "Python $ver"
$node = Get-Command npm -ErrorAction SilentlyContinue
if ($node) { Write-Ok "Node.js / npm found" }
elseif ($SkipFrontend -or (Test-Path "$Root\frontend\dist\index.html")) { Write-Warn2 "Node.js not found; using the already-built web interface"; $SkipFrontend = $true }
else { Stop-Fail "Node.js was not found and the web interface isn't built. Install Node.js LTS from https://nodejs.org/ and re-run." }
if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) { Write-Warn2 "Ollama is not installed. JARVIS will start, but chat needs it: https://ollama.com/download  then:  ollama pull qwen2.5:1.5b" }

Write-Step "Python environment (backend\.venv)"
Push-Location "$Root\backend"
try {
    if (-not (Test-Path ".venv\Scripts\python.exe")) { & python -m venv .venv; if ($LASTEXITCODE) { throw "could not create the virtual environment" } }
    & $Py -m pip install --disable-pip-version-check --quiet --upgrade pip
    $req = if ($Dev) { "requirements-dev.txt" } else { "requirements.txt" }
    & $Py -m pip install --disable-pip-version-check -r $req
    if ($LASTEXITCODE) { throw "installing $req failed (is the internet connected?)" }
    if ($Desktop) {
        & $Py -m pip install --disable-pip-version-check -r ..\desktop\requirements.txt
        if ($LASTEXITCODE) { throw "installing the desktop shell failed" }
    }
    Write-Ok "Python packages installed"
} catch { Pop-Location; Stop-Fail $_.Exception.Message }
Pop-Location

if (-not $SkipFrontend) {
    Write-Step "Web interface"
    Push-Location "$Root\frontend"
    try {
        & npm install --no-audit --no-fund
        if ($LASTEXITCODE) { throw "npm install failed" }
        & npm run build
        if ($LASTEXITCODE) { throw "building the web interface failed" }
        Write-Ok "built frontend\dist"
    } catch { Pop-Location; Stop-Fail $_.Exception.Message }
    Pop-Location
}

if ($Models) {
    Write-Step "Downloading speech, voice and wake-word models (one time)"
    Push-Location "$Root\backend"
    & $Py -m jarvis.prefetch
    if ($LASTEXITCODE) { Write-Warn2 "Some downloads failed; JARVIS still works and will retry when you first use them." }
    Pop-Location
}

Write-Step "Health check"
Push-Location "$Root\backend"
& $Py -m jarvis.doctor
$health = $LASTEXITCODE
Pop-Location

Write-Host ""
if ($health -eq 0) { Write-Host "Setup complete." -ForegroundColor Green }
else { Write-Host "Setup finished, but the health check found problems (see FAIL above)." -ForegroundColor Yellow }
Write-Host "Start in the browser:   scripts\run-web.ps1"
Write-Host "Start as a desktop app: scripts\run-desktop.ps1   (set up with -Desktop first)"
Write-Host "One-time voice downloads (so voice works offline):  scripts\setup.ps1 -Models"
exit $health
