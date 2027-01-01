# computer-use

[← Packages](../README.md#packages) · **Live skill** · **External Windows installation**

Use [Cua Driver](https://cua.ai/docs/cua-driver/quickstart) for Windows apps
from WSL. Use the [browser connection](../chrome/README.md#visible-agent-tabs)
for web pages. Both workflows stay in the current chat.

## Windows setup

Install the provider's Windows build in the signed-in desktop session. Make
the installed Windows executable available as `cua-driver` on the WSL PATH.
Keep this machine-specific link and Cua's settings outside the repository.
`./install.sh --apply links` links the [shared skill](../agents/.agents/skills/cua-driver/SKILL.md)
for Codex, OpenCode, Claude and Antigravity. It leaves Windows permissions alone.

WSL interop can require host execution approval. Keep the daemon in standard
mode. Use `cua-driver list-tools` and `cua-driver describe TOOL` for the
installed build.

## Updating Windows

Check `cua-driver update --json` and the provider's [release tags](https://github.com/trycua/cua/releases?q=cua-driver-rs-v).
The updater can lag newly published Windows packages. Once desktop tasks and
recordings have finished, run the [provider installer](https://cua.ai/driver/install.ps1)
in Windows PowerShell. The installer refreshes the
[logon task](../systemd/README.md#startup-and-timers) and stops the old daemon.

```powershell
$installer = Invoke-RestMethod https://cua.ai/driver/install.ps1
& ([scriptblock]::Create($installer)) -Channel stable -NoPathUpdate
```

If `cua-driver status` reports a stopped daemon, run `cua-driver autostart kick`.
From WSL, check `cua-driver status`, `cua-driver doctor` and `cua-driver update --json`.
To select a specific published build, replace `-Channel stable` with
`-Release 0.91.1` for [Windows 0.91.1](https://github.com/trycua/cua/releases/tag/cua-driver-rs-v0.91.1).
The executable path stays the same across upgrades.

## Visible pointer

Use `cua-driver config show` to check the running daemon. Windows 0.91.1
exposes `agent_cursor.enabled` and `cursor.badges`. Keep the pointer enabled
and badges minimal. Physical pointer input requires explicit permission.

Only use the [motion settings](https://cua.ai/docs/cua-driver/guides/operate#choose-your-cursor)
below on builds that list them, such as Windows 0.86.0. Windows 0.87.0
does not expose these controls.

```sh
cua-driver config set cursor.motion.style adaptive
cua-driver config set cursor.motion.timing fitts
cua-driver config set cursor.rotate lean
cua-driver config set cursor.motion.effects.ripple true
```

## Fast mode and foreground fallback

Cua's [experimental fast path](https://cua.ai/docs/cua-driver/reference/mcp-tools/batch-recording-and-settings)
checks cached targets and can return smaller updates. Read the window again on
`target_changed`. Keep explicit observation and verification. Set
`include_screenshot: false` on every controls-only read.

Check `cua-driver describe set_config` first. Windows 0.91.1 does not list
`fast_path`. On builds that do, `cua-driver set_config '{"fast_path":"on"}'` sets the running daemon.
`setx.exe CUA_DRIVER_FAST_PATH on` sets the Windows user default for future
starts. Use `off` in both commands to disable it.

Recording and foreground fallback are options for individual tasks. The shared
skill reads optional user preferences from `~/.config/agents/cua.md` outside Git.
Foreground fallback can activate the target window and move the mouse once if
background delivery is refused. It does not authorize additional actions.

## Task recording

Only record an authorized, non-sensitive task. Check `get_recording_state` first.
Leave any existing recording alone. Use `start_recording` with the task's unique
`session`, a fresh absolute Windows `output_dir` in private local storage,
`include_accessibility_tree: false` and `record_video: false`. Verify the owner
and reuse that session on every call. Avoid the daemon-wide recorder.

Record only `run_steps` actions on a specific PID and window ID. A token alone
may leave the capture unscoped even with video off. Recordings include action
arguments and before/after images. Text redaction leaves images unchanged. Stop before sensitive
content, credential entry, a human handoff or any action without a fixed window.
Use `end_session` and verify recording ended. `stop_recording` can stop someone
else's recording. Keep local captures outside Git.

## Quick checks

| Need | Provider feature |
| --- | --- |
| Inspect controls | `get_window_state` with `include_screenshot: false` |
| Read changes | `since: "latest"` with the same window, session, query and limits. Use the returned snapshot ID for subsequent actions |
| Inspect pixels | `get_window_state` with `max_image_dimension: 0` for native resolution. For a preview only, add `include_accessibility_tree: false` and `display_only: true`. Preview pixels cannot target actions |
| Fill a form | [`run_steps`](https://cua.ai/docs/cua-driver/reference/mcp-tools/batch-recording-and-settings) with named controls and `observe: {}` |
| Check the outcome | [`verify_state`](https://cua.ai/docs/cua-driver/reference/mcp-tools/apps-windows-and-screen) for a bounded condition on that window |

For [WSLg windows](https://github.com/microsoft/wslg/issues/1116), a Windows
geometry readback cannot establish Linux input alignment. Follow the skill's
restrictions on moving and resizing those windows. [Agent Baton](../agent-baton/README.md)
owns human handoffs and secret entry.

## Windows tray icons and popup menus

Keep recording and full-display capture off. Start with
[`list_windows`](https://cua.ai/docs/cua-driver/reference/mcp-tools/apps-windows-and-screen#list_windows)
for the owning PID and `get_window_state` with `include_screenshot: false`.
Windows Cua 0.87.0 can omit the taskbars and native popup menus. To check
Explorer's shell windows without printing unrelated window titles, set
`pid` to Explorer's PID and `session` to the current Cua session label.

```sh
cua-driver debug_window_info "$(jq -cn --argjson pid "$pid" --arg session "$session" '{pid,session}')" |
  jq '.windows[] | select(.class_name | IN("Shell_TrayWnd", "Shell_SecondaryTrayWnd", "NotifyIconOverflowWindow")) | {class_name,hwnd}'
```

A diagnostic HWND may still fail as a Cua window ID. Report that gap.
For read-only checks, verify the owner and class again before using
[UI Automation from the handle](https://learn.microsoft.com/en-us/dotnet/api/system.windows.automation.automationelement.fromhandle).
Search only the notification area (`TrayNotifyWnd`) or the open overflow
window for the expected accessible name. Absence from a closed flyout is inconclusive.

For an app you control, check the icon rectangle with
[Shell_NotifyIconGetRect](https://learn.microsoft.com/en-us/windows/win32/api/shellapi/nf-shellapi-shell_notifyicongetrect)
using the registered GUID or callback HWND and icon ID. Inspect the app's
own popup **HMENU** with [GetMenuItemInfoW](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-getmenuiteminfow).
An HWND cannot substitute for an HMENU. Neither check authorizes clicking
coordinates or invoking menu commands.

## ChatGPT on Windows

Opening the app alone doesn't attach its desktop controls to a running WSL CLI
thread. [Windows and WSL have separate session stores by default](https://learn.chatgpt.com/docs/app/windows).
The WSL adapter stays scoped to Chrome. Cua handles the desktop independently.
