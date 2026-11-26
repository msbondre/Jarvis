# Start the native desktop window (starts the backend automatically)
$root = Split-Path $PSScriptRoot -Parent
& "$root\backend\.venv\Scripts\python.exe" "$root\desktop\main.py"
