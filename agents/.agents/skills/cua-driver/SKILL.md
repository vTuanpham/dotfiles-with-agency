---
name: cua-driver
description: Inspect or operate Windows desktop applications from WSL with Cua. Use the harness browser for web pages.
---

# Windows desktop control

Use the installed Windows `cua-driver` directly. If unavailable, check the
[host setup](../../../../computer-use/README.md). Reuse the running daemon.
For unfamiliar actions read `cua-driver describe TOOL` once. Use short commands
with the provider's JSON arguments and a unique, non-sensitive session label.
Check `~/.config/agents/cua.md` if present for the user's recording and
foreground preferences. A current task restriction takes precedence.

1. Find the exact app and window with `list_windows`. Use `get_window_state`
   with its PID and window ID. Start with `include_screenshot: false` for controls.
   Check completeness. Narrow the tree with `query`. For pixel detail, request
   a window screenshot with `max_image_dimension: 0` for native resolution.
2. If recording is requested, follow [task recording](../../../../computer-use/README.md#task-recording)
   before acting. Use `run_steps` with explicit `pid`, `window_id`, named controls
   and `observe: {}` up to the next decision or approval. Keep the pointer visible.
   Start in the background. When authorized, set `foreground_fallback: true`
   for a single retry if the application refuses background delivery.
3. Check each step and the observed changes. Use `verify_state` for a specific
   expected outcome. If the window changes, a target goes stale or delivery
   is uncertain, read again before acting. Never blindly replay a batch.
4. End only this task's session with `end_session` to stop its recording and remove its cursor.
   Close only disposable windows created for this task. Leave the daemon running.

For missing notification icons or native menus, use the
[scoped tray checks](../../../../computer-use/README.md#windows-tray-icons-and-popup-menus).

One coordinator owns the desktop. Windows sessions share the human's apps.
Physical input and focus changes require explicit permission.
Do not move or resize WSLg windows hosted by `msrdc.exe` through Windows.
The displayed frame can move independently of Linux click targets.

Keep screenshots and traces private. Observe only the necessary window.
Use Agent Baton for secret entry. Never put credentials in Cua arguments or
capture them in a snapshot. During a human-only handoff, wait for its return
before observing or acting, even in harnesses without a guard hook.
