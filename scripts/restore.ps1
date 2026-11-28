<#
.SYNOPSIS  Put a backup back. With no -Archive it lists the backups you have.
.EXAMPLE   scripts\restore.ps1 -Archive data\backups\manual\jarvis-backup-20260101-090000.zip
Close JARVIS first. Your current data is saved before it is replaced, so a restore can itself be undone.
#>
param([string]$Archive, [switch]$Yes)
. "$PSScriptRoot\_common.ps1"
Assert-Installed
Push-Location "$Root\backend"
if (-not $Archive) {
    & $Py -m jarvis.maintenance list
    Write-Host "`nTo restore one:  scripts\restore.ps1 -Archive <path to the .zip>"
    Pop-Location
    exit 0
}
$full = Resolve-Path $Archive -ErrorAction SilentlyContinue
if (-not $full) { Pop-Location; Stop-Fail "I can't find $Archive" }
$a = @("-m", "jarvis.maintenance", "restore", $full.Path)
if ($Yes) { $a += "--yes" }
& $Py @a
$code = $LASTEXITCODE
Pop-Location
exit $code
