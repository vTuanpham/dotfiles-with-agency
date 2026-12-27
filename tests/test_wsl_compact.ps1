# Windows PowerShell 5.1. No registration or WSL commands. The test window starts minimized.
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

# Exercise the actual timer, redirected output, log and success marker with a harmless process.
$homeDir = (New-Item -ItemType Directory -Path (Join-Path $env:TEMP ([guid]::NewGuid()))).FullName
$success = Join-Path $homeDir 'last-success'
$wsl = 'NoSuchWslCommand'
function Get-DiskInfo { return $null }
function Start-Compact {
    $info = [Diagnostics.ProcessStartInfo]::new($env:ComSpec, "/d /u /c echo Sample output & exit $testExit")
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardOutput = $info.RedirectStandardError = $true
    $info.StandardOutputEncoding = $info.StandardErrorEncoding = [Text.Encoding]::Unicode
    return [Diagnostics.Process]::Start($info)
}
try {
    $testExit = 0
    Show-CompactWindow 'Compact'
    $marker = Get-Content $success -Raw
    $log = Get-Content "$homeDir\last-run.log" -Raw -Encoding UTF8
    if ($log -notmatch 'Sample output' -or $log -notmatch 'Safe to reopen') { throw 'Missing completion log' }
    $testExit = 7
    try {
        Show-CompactWindow 'Compact'
        throw 'Expected failure'
    } catch {
        if ($_.Exception.Message -notmatch 'exited with code 7') { throw }
    }
    if ((Get-Content $success -Raw) -ne $marker) { throw 'Failure replaced success' }
} finally {
    Remove-Item -LiteralPath $homeDir -Recurse
}

# The shortcut must work without a running distro, a WSL binary or a toast.
$app = "WslCompactTest-$PID"
$Mode = 'Manual'
$script:actions = @()
function Show-CleanupToast { throw 'Manual mode requested a notification' }
function Show-CompactWindow($plan) { $script:actions += $plan }
[void](Invoke-Cleanup)
if (($actions -join ',') -ne 'Manual') { throw 'Expected a manual confirmation window' }
if ((Format-Size 1GB) -ne ('{0:N1} GiB' -f 1)) { throw 'Unexpected disk units' }

# Simulate a successful manual run while the scheduled toast is pending.
$Mode = 'Check'
$success = Join-Path $env:TEMP ([guid]::NewGuid())
$promptFile = "$success.prompt"
function Get-CleanupPlan { return 'Remind' }
function Show-CleanupToast { Set-Content -LiteralPath $success -Value 'done'; return $true }
try {
    [void](Invoke-Cleanup)
    if (!(Test-Path $success) -or $actions.Count -ne 1) { throw 'Stale reminder ran again' }
} finally {
    Remove-Item -LiteralPath $success -ErrorAction SilentlyContinue
}
'WSL cleanup checks passed'
