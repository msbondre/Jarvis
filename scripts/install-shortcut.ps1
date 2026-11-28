<#
.SYNOPSIS  Add a "JARVIS" shortcut to your Desktop and Start menu that opens the desktop app with no console window.
.PARAMETER Remove  delete those shortcuts again
#>
param([switch]$Remove, [string]$DesktopDir = [Environment]::GetFolderPath("Desktop"), [string]$StartMenuDir = [Environment]::GetFolderPath("Programs"))
. "$PSScriptRoot\_common.ps1"
$places = @($DesktopDir, $StartMenuDir)
if ($Remove) {
    foreach ($p in $places) { Remove-Item (Join-Path $p "JARVIS.lnk") -ErrorAction SilentlyContinue }
    Write-Host "Shortcuts removed." -ForegroundColor Green
    exit 0
}
Assert-Installed
& $Py -c "import webview" 2>$null
if ($LASTEXITCODE -ne 0) { Stop-Fail "The desktop window component isn't installed. Run:  scripts\setup.ps1 -Desktop" }
$ws = New-Object -ComObject WScript.Shell
foreach ($p in $places) {
    $lnk = $ws.CreateShortcut((Join-Path $p "JARVIS.lnk"))
    $lnk.TargetPath = $PyW
    $lnk.Arguments = "`"$Root\desktop\main.py`""
    $lnk.WorkingDirectory = $Root
    $lnk.Description = "JARVIS local AI assistant"
    $lnk.Save()
    Write-Ok "created $($lnk.FullName)"
}
