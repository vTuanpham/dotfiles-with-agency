# Windows PowerShell 5.1. The installed task must work with Ubuntu completely stopped.
param([ValidateSet('Install', 'Check', 'Manual')][string]$Mode)
$ErrorActionPreference = 'Stop'
$homeDir = Join-Path $env:LOCALAPPDATA 'WslCompact'
$success = Join-Path $homeDir 'last-success'
$promptFile = Join-Path $homeDir 'last-prompt'
$wsl = Join-Path $env:SystemRoot 'System32\wsl.exe'
$app = 'WslCompact'
$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$schedule = [TimeSpan]::Parse('03:23:00')

function Install-Reminder {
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

    $path = Join-Path ([Environment]::GetFolderPath('Programs')) 'Compact WSL.lnk'
    $link = (New-Object -ComObject WScript.Shell).CreateShortcut($path)
    $link.TargetPath = $console
    $link.Arguments = "$launch -Mode Manual"
    $link.WorkingDirectory = $homeDir
    $link.IconLocation = "$env:SystemRoot\System32\cleanmgr.exe,0"
    $link.Description = 'Ask before stopping Ubuntu and reclaiming disk space'
    $link.Save()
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

function Show-CleanupToast([string]$Result) {
    [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime] | Out-Null
    [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType=WindowsRuntime] | Out-Null
    $notifier = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app)
    $xml = New-Object Windows.Data.Xml.Dom.XmlDocument
    if ($Result) {
        $xml.LoadXml("<toast><visual><binding template=""ToastGeneric""><text>$Result</text></binding></visual><audio silent=""true""/></toast>")
        $notifier.Show([Windows.UI.Notifications.ToastNotification]::new($xml))
        return
    }

    $xml.LoadXml(@'
<toast scenario="reminder" launch="compact">
  <visual><binding template="ToastGeneric">
    <text>Click to compact Ubuntu</text>
    <text>Compacting stops Ubuntu and all its jobs. Save your work first.</text>
  </binding></visual>
  <actions>
    <action content="Compact now" activationType="foreground" arguments="compact"/>
    <action content="Later" activationType="system" arguments="dismiss"/>
  </actions>
  <audio silent="true"/>
</toast>
'@)
    $toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
    $toast.Tag = 'ubuntu'
    $toast.Group = $app
    $timeout = [TimeSpan]::FromMinutes(15)
    $toast.ExpirationTime = [DateTimeOffset]::Now.Add($timeout)

    # Windows PowerShell 5.1 cannot use Register-ObjectEvent with WinRT.
    Add-Type -TypeDefinition @'
using System.Threading.Tasks;
public class ToastReply {
    public readonly TaskCompletionSource<object> Result = new TaskCompletionSource<object>();
    public void Reply(object sender, object args) { Result.TrySetResult(args); }
}
'@
    $reply = [ToastReply]::new()
    foreach ($name in 'Activated','Dismissed','Failed') {
        $add = $toast.GetType().GetMethod("add_$name")
        $handler = [Delegate]::CreateDelegate($add.GetParameters()[0].ParameterType, $reply, $reply.GetType().GetMethod('Reply'))
        [void]$add.Invoke($toast, @($handler))
    }
    if ($null -ne $notifier.Setting -and $notifier.Setting -ne 'Enabled') {
        throw "Windows notifications unavailable: $($notifier.Setting)"
    }
    $notifier.Show($toast)
    try {
        Set-Content -LiteralPath $promptFile -Value (Get-Date -Format o)
        if (!$reply.Result.Task.Wait($timeout)) { return $false }
        $eventArgs = $reply.Result.Task.Result
        if ($eventArgs.ErrorCode) { throw $eventArgs.ErrorCode }
        return $eventArgs -is [Windows.UI.Notifications.ToastActivatedEventArgs, Windows.UI.Notifications, ContentType=WindowsRuntime] -and $eventArgs.Arguments -ceq 'compact'
    } finally {
        $notifier.Hide($toast)
    }
}

function Confirm-ManualCleanup {
    Add-Type -AssemblyName PresentationFramework
    $window = [Windows.Markup.XamlReader]::Parse(@'
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
    Title="Compact WSL" WindowStartupLocation="CenterScreen" Topmost="True"
    ResizeMode="NoResize" SizeToContent="Height" Width="400" FontSize="14">
  <StackPanel Margin="20,16">
    <TextBlock FontSize="18" FontWeight="SemiBold">Compact Ubuntu's disk?</TextBlock>
    <TextBlock Margin="0,8,0,18" TextWrapping="Wrap">This stops Ubuntu and all running jobs. Save your work first. Wait for completion before reopening Ubuntu.</TextBlock>
    <StackPanel Orientation="Horizontal" HorizontalAlignment="Right">
      <Button IsCancel="True" IsDefault="True" Padding="16,6" Margin="0,0,8,0">Cancel</Button>
      <Button Name="Compact" Padding="16,6">Compact now</Button>
    </StackPanel>
  </StackPanel>
</Window>
'@)
    $window.FindName('Compact').Add_Click({ $window.DialogResult = $true })
    return $window.ShowDialog() -eq $true
}

function Invoke-Compact($plan) {
    "Started $plan at $(Get-Date -Format o)" | Set-Content -LiteralPath "$homeDir\last-run.log"
    & $wsl --manage Ubuntu --compact *>> "$homeDir\last-run.log"
    if ($LASTEXITCODE -ne 0) { throw "Compact exited $LASTEXITCODE" }
    Set-Content -LiteralPath $success -Value (Get-Date -Format o)
}

function Invoke-Cleanup {
    $plan = 'Manual'
    if ($Mode -eq 'Check') {
        $last = (Get-Item -LiteralPath $success -ErrorAction SilentlyContinue).LastWriteTime
        $prompt = (Get-Item -LiteralPath $promptFile -ErrorAction SilentlyContinue).LastWriteTime
        $locked = Get-Process LogonUI -ErrorAction SilentlyContinue |
            Where-Object SessionId -eq (Get-Process -Id $PID).SessionId
        $plan = Get-CleanupPlan (Get-Date) $last $prompt $locked
        if ($plan -eq 'Skip') { return }
        # An unseen scheduled toast must never block a launch from Start.
        if ($plan -eq 'Remind' -and !(Show-CleanupToast)) { return }
    }

    # Task Scheduler's IgnoreNew does not cover launches from Start.
    $owner = $false
    $mutex = [Threading.Mutex]::new($true, "Global\$app-$sid", [ref]$owner)
    try {
        if (!$owner) {
            if ($Mode -eq 'Manual') { return 'Compact WSL is already open or running.' }
            return
        }
        if ($Mode -eq 'Manual') {
            if (!(Confirm-ManualCleanup)) { return }
        } elseif ((Get-Item -LiteralPath $success -ErrorAction SilentlyContinue).LastWriteTime -ne $last) {
            return # A manual run finished while this reminder was waiting.
        }
        Invoke-Compact $plan
        return 'Ubuntu disk compacted. You can reopen your terminal.'
    } finally {
        if ($owner) { $mutex.ReleaseMutex() }
        $mutex.Dispose()
    }
}

if ($Mode -eq 'Install') {
    Install-Reminder
} elseif ($Mode) {
    $failure = $null
    try {
        $message = Invoke-Cleanup
    } catch {
        $failure = $_
        "$((Get-Date).ToString('o')) $_" | Add-Content -LiteralPath "$homeDir\errors.log"
        $message = "Cleanup failed. See $homeDir\errors.log"
    }
    if ($message) {
        if ($Mode -eq 'Manual') {
            Add-Type -AssemblyName PresentationFramework
            [void][Windows.MessageBox]::Show($message, 'Compact WSL')
        } else {
            Show-CleanupToast $message
        }
    }
    if ($failure) { throw $failure }
}
