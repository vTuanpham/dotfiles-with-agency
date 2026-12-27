# gemini

[← Packages](../README.md#packages) · **Snapshot + live + merged hooks** · `./install.sh --apply snapshots links hooks`

Antigravity CLI (`agy`) configuration:

- `.gemini/AGENTS.md`: an appendable Antigravity global file. Its
  [native include](https://antigravity.google/docs/rules#file-includes) loads the
  shared instructions (`agents/`) before any Antigravity preferences.
- `.gemini/config/skills/agent-bridge` and `.../agent-baton`: the shared skills.
- The nine [pstack engineering skills](../agents/README.md#engineering-skills) link directly from `agents/`.
- The shared `python-project` skill also links from `agents/`.
- `.gemini/config/hooks.json`: named hooks merged additively by
  `./install.sh --apply hooks`. The shared [process guard](../shell/README.md#agent-process-matching)
  checks `run_command` automatically; `/hooks` shows active hooks. Existing named
  hooks and local disabled overrides are preserved.
  The [Bridge hook](../agent-bridge/src/agent_bridge/guide/messages.md#setup-and-import-api)
  registers roots on their first approved `run_command` when started outside the
  interactive shell launcher.

The CLI's own `~/.gemini/antigravity-cli/settings.json` (permission grants, trusted workspaces) is not
tracked because it lists local project paths. See [Agent Bridge's root-access setup](../agent-bridge/README.md#restore-and-root-access)
for its machine-local grants.

## Remote Control

Interactive Bash and Zsh sessions start `agy` with `--remote-control`,
including when resuming a conversation. The link appears in the terminal and
opens the same conversation on a browser signed in to your Google account.
For a session already open, run `/remote-control`. Use `/remote-control off`
to disconnect that session. [Antigravity Remote Control](https://antigravity.google/docs/remote-control?tab=cli#interactive-mode)

On Linux, `./install.sh --apply agy-launcher` installs the Bridge-aware `agy`
command at the existing CLI path. It also works from shells that were already
open. The installer preserves the native executable at
`~/.local/libexec/antigravity/agy`.

### Updating AGY

Close AGY terminals and workers, then run `agy update`. The launcher sets
[Google's automatic update opt-out](https://antigravity.google/docs/cli/troubleshooting/)
for normal launches. Replacing the running executable can leave sandboxed
commands looking for a deleted `.old` file. Restart an affected session to recover.

The launcher uses Linux `flock` to share the installation across sessions
and give updates exclusive access. A conflicting launch or update exits
immediately so you can retry later. Direct execution of the native binary
and external installers bypass the lock. For a reinstall, close AGY first
and pass `--dir "$HOME/.local/libexec/antigravity"` to Google's installer.

## Cache and thread reuse

No fixed prompt-cache TTL is established here. Use the harness's actual usage
reporting rather than importing another provider's cache lifetime. Keep related
context when it is useful; start fresh for unrelated or oversized conversations.
