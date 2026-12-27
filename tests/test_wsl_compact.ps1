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
$listExit = 1
Assert-Plan Remind $sunday
$listExit = 0
foreach ($row in '* Ubuntu Running 2','Ubuntu-Dev Stopped 2','Ubuntu Stopped 1','') {
    Assert-Plan Remind $sunday
    Assert-Plan Skip $sunday $null $null $true
}

# The shortcut must work without a running distro, a WSL binary or a toast.
$app = "WslCompactTest-$PID"
$wsl = 'NoSuchWslCommand'
$Mode = 'Manual'
$script:actions = @()
function Show-CleanupToast { throw 'Manual mode requested a notification' }
function Confirm-ManualCleanup { $script:actions += 'confirm'; return $answer }
function Invoke-Compact($plan) { $script:actions += $plan }
$answer = $false
if ((Invoke-Cleanup) -or ($actions -join ',') -ne 'confirm') { throw 'Cancel failed' }
$answer = $true
[void](Invoke-Cleanup)
if (($actions -join ',') -ne 'confirm,confirm,Manual') { throw 'Expected one confirmed manual run' }

# Simulate a successful manual run while the scheduled toast is pending.
$Mode = 'Check'
$success = Join-Path $env:TEMP ([guid]::NewGuid())
$promptFile = "$success.prompt"
function Get-CleanupPlan { return 'Remind' }
function Show-CleanupToast { Set-Content -LiteralPath $success -Value 'done'; return $true }
try {
    [void](Invoke-Cleanup)
    if (!(Test-Path $success) -or $actions.Count -ne 3) { throw 'Stale reminder ran again' }
} finally {
    Remove-Item -LiteralPath $success -ErrorAction SilentlyContinue
}
'WSL cleanup checks passed'
