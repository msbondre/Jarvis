<#
.SYNOPSIS  Back up your JARVIS data (memories, tasks, reminders, conversations, automation log) to data\backups\manual.
.PARAMETER IncludeSecrets  also include the encrypted Google sign-in (it only works for your Windows account)
Safe to run while JARVIS is open.
#>
param([switch]$IncludeSecrets)
. "$PSScriptRoot\_common.ps1"
Assert-Installed
Push-Location "$Root\backend"
$a = @("-m", "jarvis.maintenance", "backup")
if ($IncludeSecrets) { $a += "--include-secrets" }
& $Py @a
$code = $LASTEXITCODE
Pop-Location
exit $code
