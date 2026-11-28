<#
.SYNOPSIS  Start JARVIS and open it in your browser (http://127.0.0.1:8000).
.PARAMETER NoBrowser  don't open the browser
Stop it with Ctrl+C in this window. Logs: data\logs\jarvis.log
#>
param([switch]$NoBrowser)
. "$PSScriptRoot\_common.ps1"
Assert-Installed
$port = Get-JarvisPort
$url = "http://127.0.0.1:$port"
if (Test-JarvisRunning $port) {
    Write-Host "JARVIS is already running at $url" -ForegroundColor Green
    if (-not $NoBrowser) { Start-Process $url }
    exit 0
}
if (-not (Test-Path "$Root\frontend\dist\index.html")) { Write-Warn2 "The web interface isn't built, so the page will be empty. Run scripts\setup.ps1" }
if (-not $NoBrowser) {
    # open the browser as soon as the server answers (background job, so this window keeps running the server)
    Start-Job -ArgumentList $url -ScriptBlock {
        param($u)
        for ($i = 0; $i -lt 100; $i++) {
            try { if ((Invoke-WebRequest "$u/api/ping" -UseBasicParsing -TimeoutSec 1).StatusCode -eq 200) { Start-Process $u; break } } catch { Start-Sleep -Milliseconds 300 }
        }
    } | Out-Null
}
Write-Host "Starting JARVIS at $url  (Ctrl+C to stop)" -ForegroundColor Cyan
Push-Location "$Root\backend"
try { & $Py -m jarvis } finally { Pop-Location; Get-Job | Remove-Job -Force -ErrorAction SilentlyContinue }
exit $LASTEXITCODE
