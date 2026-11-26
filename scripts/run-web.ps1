# Start backend (serves API + built web UI) at http://127.0.0.1:8000
$root = Split-Path $PSScriptRoot -Parent
Push-Location "$root\backend"
.\.venv\Scripts\python.exe -m jarvis
Pop-Location
