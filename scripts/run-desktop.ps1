<#
.SYNOPSIS  Start JARVIS as a desktop app (its own window, no console).
.PARAMETER Console  keep a console window open and show errors (for troubleshooting)
Needs the desktop shell: scripts\setup.ps1 -Desktop.   Logs: data\logs\jarvis.log
#>
param([switch]$Console)
. "$PSScriptRoot\_common.ps1"
Assert-Installed
& $Py -c "import webview" 2>$null
if ($LASTEXITCODE -ne 0) { Stop-Fail "The desktop window component isn't installed. Run:  scripts\setup.ps1 -Desktop   (or use scripts\run-web.ps1 for the browser version)" }
if (-not (Test-Path "$Root\frontend\dist\index.html")) { Stop-Fail "The web interface isn't built. Run:  scripts\setup.ps1" }
if ($Console -or -not (Test-Path $PyW)) {
    & $Py "$Root\desktop\main.py"
    exit $LASTEXITCODE
}
Start-Process -FilePath $PyW -ArgumentList "`"$Root\desktop\main.py`"" -WorkingDirectory $Root
Write-Host "JARVIS is starting in its own window." -ForegroundColor Green
