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

Check `cua-driver status` and `cua-driver list-tools`. Use the installed
`describe` schemas for the current build. WSL interop can require host
execution approval. Keep the daemon in standard mode. The
[Windows updater](https://cua.ai/driver/install.ps1) can refresh the logon task,
connect clients and run a screen and pointer check. Review the
[startup action](../systemd/README.md) after updating.

## Visible pointer

The daemon displays a separate pointer by default. These [provider settings](https://cua.ai/docs/cua-driver/guides/operate#choose-your-cursor)
keep movements proportional to distance and target size, limit rotation and
mark clicks. New sessions inherit the saved motion settings.

```sh
cua-driver config set cursor.motion.style adaptive
cua-driver config set cursor.motion.timing fitts
cua-driver config set cursor.rotate lean
cua-driver config set cursor.motion.effects.ripple true
```

Use `cua-driver config show` to check the saved values. Keep badges minimal and
honor reduced motion. Window-scoped cursor movement is visual only. Desktop
scope moves the physical pointer.

## Fast mode and foreground fallback

Cua's [experimental fast path](https://cua.ai/docs/cua-driver/reference/mcp-tools/batch-recording-and-settings)
checks cached targets and can return smaller updates. Read the window again on
`target_changed`. Keep explicit observation and verification. On Windows 0.73.7
repeated reads still included images unless explicitly disabled.

`cua-driver set_config '{"fast_path":"on"}'` sets the running daemon.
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

Record only `run_steps` actions on a specific PID and window ID. On Windows
0.73.7 a token alone produced full-screen images even with video off. Action
arguments and before/after images are saved verbatim. Stop before sensitive
content, credential entry, a human handoff or any action without a fixed window.
Use `end_session` and verify recording ended. `stop_recording` can stop someone
else's recording. Keep local captures outside Git.

## Quick checks

| Need | Provider feature |
| --- | --- |
| Inspect controls | `get_window_state` with `include_screenshot: false` |
| Read changes | `since` with the previous snapshot ID for that window and session |
| Inspect pixels | `zoom` for a region, or `include_accessibility_tree: false` with `display_only: true` for a window preview |
| Fill a form | [`run_steps`](https://cua.ai/docs/cua-driver/reference/mcp-tools/batch-recording-and-settings) with named controls and `observe: {}` |
| Check the outcome | [`verify_state`](https://cua.ai/docs/cua-driver/reference/mcp-tools/apps-windows-and-screen) for a bounded condition on that window |

For [WSLg windows](https://github.com/microsoft/wslg/issues/1116), a Windows
geometry readback cannot establish Linux input alignment. Follow the skill's
restrictions on moving and resizing those windows. [Agent Baton](../agent-baton/README.md)
owns human handoffs and secret entry.

## ChatGPT on Windows

Opening the app alone doesn't attach its desktop controls to a running WSL CLI
thread. [Windows and WSL have separate session stores by default](https://learn.chatgpt.com/docs/app/windows).
The WSL adapter stays scoped to Chrome. Cua handles the desktop independently.
