<#
.SYNOPSIS  Check that this computer is ready to run JARVIS, and say how to fix what isn't. Changes nothing.
#>
. "$PSScriptRoot\_common.ps1"
if (-not (Test-Path $Py)) { Stop-Fail "JARVIS is not set up yet (no backend\.venv). Run:  scripts\setup.ps1" }
Push-Location "$Root\backend"
& $Py -m jarvis.doctor
$code = $LASTEXITCODE
Pop-Location
exit $code
