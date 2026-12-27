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

function Start-Compact {
    $start = [Diagnostics.ProcessStartInfo]::new($wsl, '--manage Ubuntu --compact')
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    # wsl.exe writes UTF-16LE to redirected pipes.
    $start.StandardOutputEncoding = $start.StandardErrorEncoding = [Text.Encoding]::Unicode
    return [Diagnostics.Process]::Start($start)
}

function Get-DiskInfo {
    $distro = Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Lxss\*' -ErrorAction SilentlyContinue |
        Where-Object DistributionName -eq 'Ubuntu'
    if (!$distro.BasePath) { return }
    $base = $distro.BasePath -replace '^\\\\\?\\',''
    $name = if ($distro.VhdFileName) { $distro.VhdFileName } else { 'ext4.vhdx' }
    return [IO.FileInfo]::new((Join-Path $base $name))
}

function Format-Size($bytes) {
    return '{0:N1} GiB' -f ($bytes / 1GB)
}

function Show-CompactWindow($plan) {
    Add-Type -AssemblyName PresentationFramework
    $window = [Windows.Markup.XamlReader]::Parse(@'
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
    Title="Compact WSL" WindowStartupLocation="CenterScreen" ResizeMode="CanMinimize"
    SizeToContent="Height" Width="526" FontFamily="Segoe UI" FontSize="14"
    Background="#F6F8FB" Foreground="#182B40">
  <Window.TaskbarItemInfo><TaskbarItemInfo/></Window.TaskbarItemInfo>
  <Window.Resources>
    <Style TargetType="Button">
      <Setter Property="Background" Value="#E3EAF1"/>
      <Setter Property="Foreground" Value="#243C54"/>
      <Setter Property="Padding" Value="17,8"/>
      <Setter Property="FontWeight" Value="SemiBold"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="Button">
            <Border Background="{TemplateBinding Background}" Padding="{TemplateBinding Padding}" CornerRadius="5">
              <ContentPresenter HorizontalAlignment="Center" RecognizesAccessKey="True"/>
            </Border>
            <ControlTemplate.Triggers>
              <Trigger Property="IsMouseOver" Value="True"><Setter Property="Opacity" Value="0.82"/></Trigger>
              <Trigger Property="IsPressed" Value="True"><Setter Property="Opacity" Value="0.65"/></Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>
  </Window.Resources>
  <StackPanel Margin="24,20,24,20">
    <DockPanel LastChildFill="False">
      <Path Stroke="#08796F" StrokeThickness="1.7" StrokeLineJoin="Round" VerticalAlignment="Center"
            Data="M1,5 A11,4 0 1 0 23,5 A11,4 0 1 0 1,5 M1,5 V19 C1,25 23,25 23,19 V5 M1,12 C1,18 23,18 23,12"/>
      <TextBlock Margin="10,0" VerticalAlignment="Center" FontWeight="SemiBold">Ubuntu  /  WSL 2</TextBlock>
      <TextBlock Name="State" DockPanel.Dock="Right" VerticalAlignment="Center" FontSize="12"
                 FontWeight="SemiBold" Foreground="#08796F">READY</TextBlock>
    </DockPanel>
    <TextBlock Name="TitleText" Margin="0,15,0,5" FontSize="23" FontWeight="SemiBold">Compact Ubuntu's disk?</TextBlock>
    <TextBlock Name="Hint" Foreground="#465A70" TextWrapping="Wrap" MinHeight="44" LineHeight="21">Save your work first. Ubuntu and its jobs will stop. Terminals may close, and cleanup can take tens of minutes.</TextBlock>
    <ProgressBar Name="Bar" Margin="0,14,0,14" Height="7" BorderThickness="0" Background="#DBE5EF"
                 Foreground="#07887C" AutomationProperties.Name="Compaction progress"/>
    <UniformGrid Columns="3">
      <StackPanel>
        <TextBlock Foreground="#596F84" FontSize="12">Virtual disk</TextBlock>
        <TextBlock Name="Size" FontWeight="SemiBold" FontSize="18">Unavailable</TextBlock>
      </StackPanel>
      <StackPanel>
        <TextBlock Name="FreeLabel" Foreground="#596F84" FontSize="12">Drive space free</TextBlock>
        <TextBlock Name="Free" FontWeight="SemiBold" FontSize="18">Unavailable</TextBlock>
      </StackPanel>
      <StackPanel>
        <TextBlock Foreground="#596F84" FontSize="12">Elapsed</TextBlock>
        <TextBlock Name="Elapsed" FontWeight="SemiBold" FontSize="18">00:00:00</TextBlock>
      </StackPanel>
    </UniformGrid>
    <Border Margin="0,17,0,18" Background="#15273A" CornerRadius="7" Padding="13,11">
      <StackPanel>
        <TextBlock FontSize="12" Foreground="#83DFCF" FontWeight="SemiBold" Margin="0,0,0,6">ACTIVITY</TextBlock>
        <TextBox Name="Log" FontFamily="Consolas" FontSize="13" Background="Transparent" Foreground="#E2ECF7"
            BorderThickness="0" Padding="0" IsReadOnly="True" TextWrapping="Wrap" Height="96"
            VerticalScrollBarVisibility="Auto" AutomationProperties.Name="Activity log"/>
      </StackPanel>
    </Border>
    <DockPanel LastChildFill="False">
      <Button Name="OpenLog" Background="Transparent" Foreground="#086E6A" Padding="1,8" Visibility="Hidden">Open log</Button>
      <Button Name="Action" DockPanel.Dock="Right" Background="#08796F" Foreground="White">Compact now</Button>
      <Button Name="Cancel" DockPanel.Dock="Right" IsDefault="True" IsCancel="True" Margin="0,0,10,0">Cancel</Button>
    </DockPanel>
  </StackPanel>
</Window>
'@)
    $ui = @{}
    foreach ($name in 'TitleText','Hint','Bar','State','Log','Size','FreeLabel','Free','Elapsed','Action','Cancel','OpenLog') {
        $ui[$name] = $window.FindName($name)
    }
    $logPath = Join-Path $homeDir 'last-run.log'
    $run = @{ Clock = [Diagnostics.Stopwatch]::new(); NextReport = 60; Finished = $false }
    $timer = [Windows.Threading.DispatcherTimer]::new()
    $timer.Interval = [TimeSpan]::FromSeconds(1)

    function Write-Activity($text) {
        $line = "{0:HH:mm:ss}  {1}" -f (Get-Date), $text
        if ($ui.Log.Text.Length) { $ui.Log.AppendText("`r`n") }
        $ui.Log.AppendText($line)
        $ui.Log.ScrollToEnd()
        if ($ui.OpenLog.Visibility -eq 'Visible') {
            try { [IO.File]::AppendAllText($logPath, "$line`r`n") }
            catch { $ui.OpenLog.Visibility = 'Hidden' }
        }
    }

    function Update-Meters {
        $ui.Elapsed.Text = $run.Clock.Elapsed.ToString('hh\:mm\:ss')
        # Windows can lock the VHDX during compaction. Measurements are optional.
        if (!$run.Disk) { return }
        try {
            $ui.Free.Text = Format-Size $run.Drive.AvailableFreeSpace
            $run.Disk.Refresh()
            if ($run.Disk.Exists) {
                $run.Bytes = $run.Disk.Length
                $ui.Size.Text = Format-Size $run.Bytes
            }
        } catch { $run.Bytes = $null }
    }

    function Finish-Run($problem) {
        $timer.Stop()
        $run.Clock.Stop()
        $run.Finished = $true
        Update-Meters
        $ui.Bar.IsIndeterminate = $false
        $ui.Bar.Value = 100
        $window.TaskbarItemInfo.ProgressState = 'None'
        $ui.Action.Content = 'Close'
        $ui.Action.IsDefault = $true
        if ($problem) {
            $run.Error = $problem
            $ui.State.Text = 'FAILED'
            $ui.State.Foreground = $ui.Bar.Foreground = '#B23B38'
            $ui.TitleText.Text = 'Compaction failed'
            $ui.Hint.Text = 'WSL did not confirm completion. Review the activity below before trying again.'
            Write-Activity $problem
        } else {
            $ui.State.Text = 'COMPLETE'
            $ui.TitleText.Text = 'Ubuntu is ready to reopen'
            $ui.Hint.Text = 'Compaction finished successfully. You can open your terminal again.'
            if ($run.Bytes -and $run.Before -gt $run.Bytes) {
                $ui.Hint.Text = "Virtual disk reduced by $(Format-Size ($run.Before - $run.Bytes)). You can open your terminal again."
            }
            Write-Activity "Finished in $($ui.Elapsed.Text). Safe to reopen Ubuntu."
            try { Set-Content -LiteralPath $success -Value (Get-Date -Format o) }
            catch { Write-Activity 'Could not save the schedule marker.' }
        }
        if ($run.Process) { $run.Process.Dispose() }
        if ($plan -eq 'Compact') { $window.Close() }
        elseif ($window.WindowState -eq 'Minimized') { $window.WindowState = 'Normal' }
    }

    $timer.Add_Tick({
        Update-Meters
        if (!$run.Process.HasExited) {
            if ($run.Clock.Elapsed.TotalSeconds -ge $run.NextReport) {
                Write-Activity "Still running. Free space: $($ui.Free.Text)"
                $run.NextReport = $run.Clock.Elapsed.TotalSeconds + 60
            }
            return
        }
        $exitCode = $run.Process.ExitCode
        foreach ($stream in $run.Stdout,$run.Stderr) {
            if ($stream.IsFaulted) { Write-Activity 'Could not read WSL output.'; continue }
            foreach ($line in $stream.Result -split '[\r\n]+') {
                if ($line.Trim()) { Write-Activity $line.Trim() }
            }
        }
        if ($exitCode -ne 0) { Finish-Run "WSL exited with code $exitCode." }
        else { Finish-Run }
    })

    $begin = {
        if ($run.Finished) { $window.Close(); return }
        if ($run.Clock.IsRunning) { $window.WindowState = 'Minimized'; return }
        $ui.Cancel.IsCancel = $ui.Cancel.IsDefault = $false
        $ui.Cancel.Visibility = 'Collapsed'
        $ui.Action.Content = 'Minimize'
        $ui.TitleText.Text = 'Compacting Ubuntu'
        $ui.State.Text = 'RUNNING'
        $ui.Hint.Text = 'It is normal for Ubuntu terminals to close. Wait for completion before reopening Ubuntu. You can minimize this window.'
        $ui.Bar.IsIndeterminate = $true
        $window.TaskbarItemInfo.ProgressState = 'Indeterminate'
        $run.Clock.Start()
        Update-Meters
        $run.Before = $run.Bytes
        $ui.Log.Clear()
        try {
            [IO.File]::WriteAllText($logPath, '')
            $ui.OpenLog.Visibility = 'Visible'
            $run.Process = Start-Compact
            $run.Stdout = $run.Process.StandardOutput.ReadToEndAsync()
            $run.Stderr = $run.Process.StandardError.ReadToEndAsync()
            Write-Activity "Started WSL compaction ($plan)."
            Write-Activity "Virtual disk: $($ui.Size.Text)   Free: $($ui.Free.Text)"
            $timer.Start()
        } catch { Finish-Run $_.Exception.Message }
    }

    $window.Add_Closing({
        if ($run.Clock.IsRunning) {
            $_.Cancel = $true
            $window.WindowState = 'Minimized'
        }
    })
    $ui.OpenLog.Add_Click({ Start-Process "$env:SystemRoot\System32\notepad.exe" -ArgumentList ('"{0}"' -f $logPath) })
    try {
        $run.Disk = Get-DiskInfo
        if ($run.Disk) {
            $run.Drive = [IO.DriveInfo]::new($run.Disk.Directory.Root.Name)
            $ui.FreeLabel.Text = "Free on $($run.Drive.Name.TrimEnd('\'))"
        }
    } catch { $run.Disk = $null }
    Update-Meters
    $last = Get-Item -LiteralPath $success -ErrorAction SilentlyContinue
    if ($last) { Write-Activity ('Last completed {0:MMM d, HH:mm}' -f $last.LastWriteTime) }
    if ($plan -eq 'Manual') {
        Write-Activity 'Waiting for confirmation.'
    } else {
        if ($plan -eq 'Compact') { $window.WindowState = 'Minimized' }
        $window.Add_Loaded($begin)
    }
    $ui.Action.Add_Click($begin)
    [void]$window.ShowDialog()
    if ($run.Error) {
        if ($plan -eq 'Compact') { throw $run.Error }
        $script:failure = $run.Error
    }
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
        if ($Mode -eq 'Check' -and (Get-Item -LiteralPath $success -ErrorAction SilentlyContinue).LastWriteTime -ne $last) {
            return # A manual run finished while this reminder was waiting.
        }
        Show-CompactWindow $plan
        if ($plan -eq 'Compact') { return 'Ubuntu disk compacted. You can reopen your terminal.' }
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
        $message = "Cleanup failed. See $homeDir\errors.log"
    }
    if ($failure) { "$((Get-Date).ToString('o')) $failure" | Add-Content -LiteralPath "$homeDir\errors.log" }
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
