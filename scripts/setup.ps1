# One-time setup: backend venv + deps, frontend deps + build, optional desktop shell.
param([switch]$Desktop)
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent

Push-Location "$root\backend"
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
if ($Desktop) { .\.venv\Scripts\python.exe -m pip install -r ..\desktop\requirements.txt }
Pop-Location

Push-Location "$root\frontend"
npm install
npm run build
Pop-Location

Write-Host "Setup complete. Start with: scripts\run-web.ps1  (or scripts\run-desktop.ps1)"
