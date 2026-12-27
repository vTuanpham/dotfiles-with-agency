# Windows PowerShell 5.1. No registration, actual WSL commands or UI.
. "$PSScriptRoot\..\windows\wsl-compact.ps1"
$wsl = 'Get-TestDistro'
function Get-TestDistro {
    if ("$args" -ne '--list --verbose') { throw "Unexpected WSL command $args" }
    $script:LASTEXITCODE = $listExit
    '  NAME     STATE     VERSION'
    $row
}
function Assert-Plan($Expected, $Now, $Last = $null, $Prompt = $null, $Locked = $false) {
    $actual = Get-CleanupPlan $Now $Last $Prompt $Locked
    if ($actual -ne $Expected) { throw "$Now ($row) expected $Expected, got $actual" }
}

$sunday = [datetime]'2026-12-27T03:23:00'
$monday = $sunday.AddDays(1)
$listExit = 0
$row = '* Ubuntu  Stopped   2'
Assert-Plan Compact $sunday
Assert-Plan Skip $sunday.AddMinutes(-1) $sunday.AddDays(-3)
Assert-Plan Remind $sunday.AddMinutes(5)
Assert-Plan Remind $monday
Assert-Plan Skip $monday $sunday
Assert-Plan Skip $monday $null $monday.AddHours(-1)
Assert-Plan Remind $monday $null $sunday
Assert-Plan Skip $monday $null $null $true
$Mode = 'Manual'
Assert-Plan Remind $sunday
Assert-Plan Remind $monday $sunday $monday
$Mode = 'Check'
Assert-Plan Skip $monday $sunday $monday
$listExit = 1
Assert-Plan Remind $sunday
$listExit = 0
foreach ($row in '* Ubuntu Running 2','Ubuntu-Dev Stopped 2','Ubuntu Stopped 1','') {
    Assert-Plan Remind $sunday
    Assert-Plan Skip $sunday $null $null $true
}
'WSL cleanup checks passed'
