# Windows PowerShell 5.1. The installed task must work with Ubuntu completely stopped.
param([ValidateSet('Install', 'Check')][string]$Mode)
$ErrorActionPreference = 'Stop'
$homeDir = Join-Path $env:LOCALAPPDATA 'WslCompact'
$success = Join-Path $homeDir 'last-success'
$promptFile = Join-Path $homeDir 'last-prompt'
$wsl = Join-Path $env:SystemRoot 'System32\wsl.exe'
$app = 'WslCompact'
$schedule = [TimeSpan]::Parse('03:23:00')

function Install-Reminder {
    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $scriptPath = Join-Path $homeDir 'wsl-compact.ps1'
    $console = Join-Path $env:SystemRoot 'System32\conhost.exe'
    $shell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $launch = '--headless "{0}" -NoProfile -NonInteractive -WindowStyle Hidden -File "{1}"' -f $shell, $scriptPath
    $taskArgs = [Security.SecurityElement]::Escape("$launch -Mode Check")
    $xml = @"
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Compact stopped Ubuntu on Sunday or offer a one-click reminder.</Description></RegistrationInfo>
  <Triggers>
    <CalendarTrigger>
      <StartBoundary>2024-01-01T$schedule</StartBoundary>
      <ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>
    </CalendarTrigger>
    <LogonTrigger><UserId>$sid</UserId><Delay>PT30S</Delay></LogonTrigger>
    <SessionStateChangeTrigger>
      <StateChange>SessionUnlock</StateChange><UserId>$sid</UserId><Delay>PT30S</Delay>
    </SessionStateChangeTrigger>
    <EventTrigger>
      <Subscription>&lt;QueryList&gt;&lt;Query Id="0" Path="System"&gt;&lt;Select Path="System"&gt;*[System[Provider[@Name='Microsoft-Windows-Power-Troubleshooter'] and EventID=1]]&lt;/Select&gt;&lt;/Query&gt;&lt;/QueryList&gt;</Subscription>
      <Delay>PT30S</Delay>
    </EventTrigger>
  </Triggers>
  <Principals><Principal id="User"><UserId>$sid</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable><ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
  </Settings>
  <Actions Context="User"><Exec><Command>$console</Command><Arguments>$taskArgs</Arguments></Exec></Actions>
</Task>
"@
    New-Item -ItemType Directory -Path $homeDir -Force | Out-Null
    Copy-Item -LiteralPath $PSCommandPath -Destination $scriptPath -Force
    $key = "HKCU:\Software\Classes\AppUserModelId\$app"
    New-Item $key -Force | Out-Null
    Set-ItemProperty $key -Name DisplayName -Value 'WSL cleanup'
    Register-ScheduledTask -TaskName $app -Xml $xml -Force | Out-Null
}

function Test-UbuntuStopped {
    $list = & $wsl --list --verbose
    return $LASTEXITCODE -eq 0 -and (($list -replace '\x00','') -match '^\s*\*?\s*Ubuntu\s+Stopped\s+2\s*$')
}

function Get-CleanupPlan($Now, $LastSuccess, $LastPrompt, $Locked) {
    $due = $Now.Date.AddDays(-[int]$Now.DayOfWeek).Add($schedule)
    if ($due -gt $Now) { $due = $due.AddDays(-7) }
    if ($LastSuccess -ge $due) { return 'Skip' }
    if ($LastPrompt -ge $Now.Date) { return 'Skip' }
    # Native compact terminates a running distro. Only automate a confirmed stop.
    if ($Now -lt $due.AddMinutes(5) -and (Test-UbuntuStopped)) { return 'Compact' }
    if ($Locked) { return 'Skip' }
    return 'Remind'
}

function Confirm-Compact {
    Add-Type -AssemblyName PresentationFramework
    $window = [Windows.Markup.XamlReader]::Parse(@'
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
    Title="WSL cleanup" WindowStyle="ToolWindow" ResizeMode="NoResize"
    Width="364" SizeToContent="Height" ShowInTaskbar="False" ShowActivated="False"
    Topmost="True" FontSize="14">
  <StackPanel Margin="18,14,18,16">
    <TextBlock FontWeight="SemiBold" FontSize="17">Free up disk space?</TextBlock>
    <TextBlock TextWrapping="Wrap" Margin="0,6,0,16">Compacting stops Ubuntu and all its jobs. Save your work first.</TextBlock>
    <StackPanel Orientation="Horizontal" HorizontalAlignment="Right">
      <Button Name="Later" Padding="16,5" Margin="0,0,8,0">Later</Button>
      <Button Name="Compact" Padding="16,5">Compact now</Button>
    </StackPanel>
  </StackPanel>
</Window>
'@)
    $window.Add_Loaded({
        $area = [Windows.SystemParameters]::WorkArea
        $window.Left = $area.Right - $window.ActualWidth - 14
        $window.Top = $area.Bottom - $window.ActualHeight - 14
        Set-Content -LiteralPath $promptFile -Value (Get-Date -Format o)
    })
    $window.FindName('Later').Add_Click({ $window.Close() })
    $window.FindName('Compact').Add_Click({ $window.Tag = $true; $window.Close() })
    $timer = [Windows.Threading.DispatcherTimer]::new()
    $timer.Interval = [TimeSpan]::FromMinutes(15)
    $timer.Add_Tick({ $window.Close() })
    $timer.Start()
    [void][Windows.Application]::new().Run($window)
    return $window.Tag -eq $true
}

function Show-Result($Text) {
    [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime] | Out-Null
    [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType=WindowsRuntime] | Out-Null
    $xml = New-Object Windows.Data.Xml.Dom.XmlDocument
    $xml.LoadXml("<toast><visual><binding template=""ToastGeneric""><text>$Text</text></binding></visual><audio silent=""true""/></toast>")
    $notifier = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app)
    $notifier.Show([Windows.UI.Notifications.ToastNotification]::new($xml))
}

function Invoke-Cleanup {
    $last = (Get-Item -LiteralPath $success -ErrorAction SilentlyContinue).LastWriteTime
    $prompt = (Get-Item -LiteralPath $promptFile -ErrorAction SilentlyContinue).LastWriteTime
    $locked = Get-Process LogonUI -ErrorAction SilentlyContinue |
        Where-Object SessionId -eq (Get-Process -Id $PID).SessionId
    $plan = Get-CleanupPlan (Get-Date) $last $prompt $locked
    if ($plan -eq 'Skip') { return }
    if ($plan -eq 'Remind' -and !(Confirm-Compact)) { return }

    "Started $plan at $(Get-Date -Format o)" | Set-Content -LiteralPath "$homeDir\last-run.log"
    & $wsl --manage Ubuntu --compact *>> "$homeDir\last-run.log"
    if ($LASTEXITCODE -ne 0) {
        Show-Result 'Ubuntu compaction failed. Check the WslCompact log in LocalAppData.'
        throw "Compact exited $LASTEXITCODE"
    }
    Set-Content -LiteralPath $success -Value (Get-Date -Format o)
    Show-Result 'Ubuntu disk compacted. You can reopen your terminal.'
}

if ($Mode -eq 'Install') {
    Install-Reminder
} elseif ($Mode -eq 'Check') {
    try { Invoke-Cleanup } catch {
        "$((Get-Date).ToString('o')) $_" | Add-Content -LiteralPath "$homeDir\errors.log"
        throw
    }
}
