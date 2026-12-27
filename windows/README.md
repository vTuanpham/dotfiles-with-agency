# windows

[← Packages](../README.md#packages) · **Manual** · not installed by `install.sh`

Windows terminal config and optional WSL maintenance. Copy snapshots by hand and
exclude this package from home-directory Stow commands. The snapshots assume a
WSL distro named `Ubuntu`; replace `<user>` in both configs and change the distro
and home path for your machine before copying them.

## WSL disk cleanup

For WSL 2 with `wsl.exe --manage Ubuntu --compact` support, copy
[`wsl-compact.ps1`](wsl-compact.ps1) to a local Windows folder. Run
`powershell.exe -NoProfile -File .\wsl-compact.ps1 -Mode Install` there as
the Windows user who owns Ubuntu. Repeat after edits. This installs a local
copy under `%LOCALAPPDATA%\WslCompact` so the scheduled task works while
Ubuntu is stopped. Disable the `WslCompact` task in Task Scheduler to pause it.

For manual cleanup, open **Start**, search for **Compact WSL** and select it.
The shortcut opens a Windows confirmation window without starting WSL or
waiting for notifications. **Cancel** is the default. **Compact now** stops
Ubuntu and its jobs. Ubuntu terminals can disappear during cleanup.
You can use the shortcut even when a scheduled reminder is pending.
A successful run also satisfies that reminder.

The window shows elapsed time, disk size, drive space and a timestamped
activity log. The moving bar means the command is running. WSL provides
no percentage or time estimate. Windows may report no change in disk size
until the end. The free space figure includes other activity on the drive.
Closing the window during a run minimizes it. Wait for **Ubuntu is ready
to reopen** before starting Ubuntu again. On failure, use **Open log**
to inspect the command output and exit code.

On Sundays between 03:23 and 03:28 local time, the task runs automatically
in a minimized window only if WSL reports Ubuntu stopped. After a missed
run or with Ubuntu running, Windows shows a **WSL cleanup** toast.
**Clicking the toast body or Compact now stops Ubuntu and its jobs immediately.**
Save your work first and wait for completion before reopening Ubuntu.

Windows checks daily at 03:23 and 30 seconds after sign-in, unlock or resume.
It allows missed starts and runs on battery without waking the laptop.
Allow Windows notifications for WSL cleanup. The task listens for a click
for up to 15 minutes. **Later** or expiry defers the reminder until the next
day. The task records `last-prompt`, `last-run.log`, `last-success`
and any `errors.log` in its local folder. A successful run covers the current
week until the next Sunday window. [Linux cache pruning](../systemd/README.md#startup-and-timers)
is independent.

## Terminal configuration

Windows PowerShell reads the shared Starship configuration directly from
`\\wsl$\<distro>\home\<user>\dotfiles-with-agency\starship\.config\starship.toml` through
`STARSHIP_CONFIG` in its profile. Use that tracked file rather than the
`~/.config/starship.toml` Stow symlink: Windows cannot resolve that symlink on
this machine. WSL remains the configuration owner; no Windows copy is needed.

| Repository file | Windows destination |
| --- | --- |
| `windows/ghostinthewsl/config.ghostinthewsl` | Beside the GhostInTheWSL executable (wherever you unpacked it) |
| `windows/windows-terminal/settings.json` | Windows Terminal's `LocalState\settings.json`; normally beneath `%LOCALAPPDATA%\Packages\Microsoft.WindowsTerminal_8wekyb3d8bbwe` |

Install the SauceCodePro Nerd Font Propo SemiBold face in Windows. Ghost lists
the same face as `SauceCodePro NFP SemiBold`. Open Ghost's config with `Ctrl+Shift+,`; reload it through the `Ctrl+Shift+P`
command palette. Restart Ranger after changing its plugin files.

Ghost starts new windows and tabs in your WSL home (`/home/<user>`, set in `working-directory`),
rather than the executable's Downloads folder. Use the explicit WSL path: this Windows build's
`home` option resolves the Windows user's home. Directory inheritance is disabled
for windows; this build also uses that setting when creating tabs. Explicit
launch directory overrides still take precedence. Shell startup preserves the
directory supplied by its caller.

On GhostInTheWSL 0.1.5, `+new-window` opens a window in the running instance,
but did not apply a supplied command or launch directory in a local check.
Launching a second instance with `-e` failed with `AlreadyRunning`. Use a fresh
window's shell to start a command when the existing instance is running; do not
assume upstream Ghostty's launch flags work in this Windows fork.

Ranger previews images inline only in Ghost/WSL outside tmux. Enter on
image/audio/video files opens the Windows default application in WSL. Windows
Photos may prompt before opening a file through the WSL network path.

The limited Alt-key workaround lives only in the Ghost config. It sends a
physical Escape chord and consumes duplicate translated text; it does not
install an OS keyboard remap. Live window size/opacity adjustments are not
persisted by these config snapshots.

Ghost matches Windows Terminal's Ctrl+C/Ctrl+V behavior: Ctrl+C copies selected
text as plain text and otherwise passes through to the application; Ctrl+V
pastes from the clipboard. Ctrl+Shift+C and Ctrl+Insert also copy plain text;
copying clears the selection. Right-click copies a selection or pastes when
nothing is selected. Ctrl+Shift+V remains available.

Windows-style shortcuts in Ghost close the active pane with Ctrl+Shift+W,
navigate panes with Alt+arrows, resize with Alt+Shift+arrows, and select tabs
with Ctrl+Alt+1–9. Both physical and translated Alt+number bindings are removed
so those keys reach applications. Ctrl+Shift+PageUp/Down scroll one page.
Ctrl+Shift+, opens the config file; reload configuration through the
Ctrl+Shift+P command palette. Existing Ghost pane-navigation/resize aliases
remain available.

Ghost's default Ctrl+Enter fullscreen and Ctrl+Shift+Enter split-zoom shortcuts
are unbound so applications can receive modified Enter using their negotiated
input protocol. These actions remain available in the command palette. For
other conflicts, use `keybind = <shortcut>=unbind` rather than `ignore`, which
discards input, or a fixed escape sequence that bypasses protocol negotiation.
Other terminal shortcuts remain enabled; inspect this fork's effective list with
`ghostinthewsl-v0.1.5.exe +list-keybinds` before changing them.
