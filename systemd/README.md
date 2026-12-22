# systemd

[← Packages](../README.md#packages) · **Live + reference** · `./install.sh --apply links systemd`

The reference units and PATH snippet below are live links created by `install.sh`.
The tracker unit is a reference snapshot; install its live unit through the
tracker's own CLI.

| File | What |
| --- | --- |
| `.config/environment.d/999-local-bin.conf` | Puts `~/.local/bin` on PATH for `systemd --user` units |
| `.config/systemd/user/agent-models-reference.timer` | Daily with 2h jitter; per-source probes due every 36h, with backoff |
| `.config/systemd/user/agent-models-reference.service` | Runs `stale --live`, then `refresh --poll`; changed sources generate a pending proposal. Optional private `~/.config/agent-models/environment` supplies the AA API key; never auto-applies |
| `.config/systemd/user/agent-lab-gc.timer` | Weekly cleanup of expired, explicitly retired experiments |
| `.config/systemd/user/agent-lab-gc.service` | Runs `agent-lab gc --apply`; active/kept/leased labs are protected |
| `.config/systemd/user/agent-bridge-gc.timer` | Daily cleanup of inactive Bridge workers |
| `.config/systemd/user/agent-bridge-gc.service` | Runs `agent-bridge gc --apply` to archive reports and permanently remove eligible job directories |
| `.config/systemd/user/codex-reset-tracker.service` | Reference copy of the unit that the tracker writes with `service install` |

Run `./install.sh --apply links systemd` to link the units and enable the timers.
[Agent Lab](../agent-lab/README.md#retirement-and-cleanup) and
[Bridge](../agent-bridge/README.md) each enforce their own deletion checks.

## Startup and timers

These pieces run without a terminal. WSL timers and services run while WSL is
running; the Windows tracker task can wake it.

| Where | What | Notes |
| --- | --- | --- |
| WSL `systemd --user` | `codex-reset-tracker.service` | The tracker is its own repo, [vTuanpham/codex-reset-tracker](https://github.com/vTuanpham/codex-reset-tracker); the unit here is a copy of what `service install` writes |
| WSL `systemd --user` | `agent-models-reference.timer` | Daily drift check and light conditional poll; changed sources only, pending review required |
| WSL `systemd --user` | `agent-lab-gc.timer` | Weekly `agent-lab gc --apply`, using each retired lab's grace period |
| WSL `systemd --user` | `agent-bridge-gc.timer` | Daily `agent-bridge gc --apply`, within 15 minutes of midnight or after a missed run |
| WSL `systemd` | `tailscaled`, plus the `tailscale serve` TCP forwards for the baton phone path | The forwards persist in Tailscale's own state |
| User crontab | hourly Codex model-catalog refresh | Documented in `codex/.codex/model-catalogs/README.md`; check with `crontab -l` |
| Windows Task Scheduler | `CodexResetTracker`: wakes WSL and starts the tracker at logon, unlock and wake | Created by the tracker's `windows-startup install --force`; runs `wsl.exe` through `conhost.exe --headless` so no console opens |
| Windows Task Scheduler | `cua-driver-serve`: starts the cua-driver daemon at logon | The [GUI launcher](../windows/hidden-run.js) starts the registered PowerShell action hidden and returns its exit code. Reapply after an update that restores the original action |

From the repo root in Windows PowerShell, wrap the original CUA action:

```powershell
$script = Join-Path $env:LOCALAPPDATA 'Programs\Cua\hidden-run.js'
Copy-Item -LiteralPath .\windows\hidden-run.js -Destination $script
$a = (Get-ScheduledTask -TaskName cua-driver-serve).Actions[0]
if ($a.Execute -match '(?:^|\\)powershell\.exe$' -and $a.Arguments -match '^(.*) -Command "(.+)"$') {
  $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($Matches[2]))
  $command = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe $($Matches[1]) -EncodedCommand $encoded"
  $action = @{ Execute = "$env:SystemRoot\System32\wscript.exe"
               Argument = '//B //NoLogo //E:JScript "{0}" "{1}"' -f $script, $command }
  if ($a.WorkingDirectory) { $action.WorkingDirectory = $a.WorkingDirectory }
  Set-ScheduledTask -TaskName cua-driver-serve -Action (New-ScheduledTaskAction @action)
}
```

The Windows tasks and the crontab are machine-local and are not in this repository.
To restore the tracker on a new machine: clone its repo, run `./install.sh`,
`uv run codex-reset-tracker init-config`, `uv run codex-reset-tracker telegram`,
`uv run codex-reset-tracker service install`, then `windows-startup install --force`.
