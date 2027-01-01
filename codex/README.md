# codex

[← Packages](../README.md#packages) · **Snapshot + live** · `./install.sh --apply snapshots links hooks`

Codex CLI config under `~/.codex`.

- `AGENTS.md`: **live** Codex-specific file. It instructs Codex to read the shared
  `~/.config/agents/AGENTS.md`, then apply any Codex preferences appended here.
  Codex's [global instruction loader](https://learn.chatgpt.com/docs/agent-configuration/agents-md)
  does not document Claude-style imports.
- `skills/codex-wake/`: **live** Codex-only skill, installed under `~/.codex/skills`;
  loaded on demand for background wake-ups. Invoke explicitly as `$codex-wake`.
- `config.toml`: model, agents, plugins, features and the status line. A snapshot. Machine-local state
  (trusted projects, hook trust hashes, UI hints) is deliberately not tracked; Codex asks again.
- `statusline.py` is the **live** [Orbit](#orbit-status-line) MCP provider.
- `hooks.json`: [automatic task notifications](../codex-wake/README.md), RTK/Baton checks, the [process-match guard](../shell/README.md#agent-process-matching)
  and the [browser idle reminder](../chrome/README.md#idle-reminder). `install.sh --apply hooks`
  adds any that the live `~/.codex/hooks.json` lacks, keeping the rest; Codex then asks you to trust them
  with `/hooks`.
- The `ponytail` plugin is enabled in `config.toml` (`[plugins."ponytail@ponytail"]` and
  `[marketplaces.ponytail]`); see "Plugin: ponytail" in the top-level README. Its own hooks are not tracked
  here; Codex asks you to trust them with `/hooks`. A Git marketplace refresh can invalidate those approvals
  when Codex fingerprints the cache's Git metadata. A local marketplace with a pinned bundle avoids
  automatic Git refreshes and can be updated manually. [Codex issue #63133](https://github.com/openai/codex/issues/63133)
- `preferred-codex-settings.config.toml`: an alternative set of preferred model and effort settings.

`model_context_window = 1_000_000` targets one million tokens across model switches
and new models. [Codex caps the target](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/models-manager/src/model_info.rs#L17-L26)
at the selected model's advertised maximum when present. The usable window and
auto-compaction threshold stay under Codex control. On older installs, replace
`model_catalog_json` with this setting and remove the `model-catalogs/refresh.sh`
crontab entry so Codex uses its own catalog.

[Agent Bridge](../agent-bridge/README.md) drives Codex workers;
the separate `codex-auth` tool manages account selection and reads locally cached quota.

Chrome control in WSL uses a locally registered `node_repl` MCP server and the
app's unchanged Chrome skill. The [browser adapter guide](../chrome/README.md#chatgpt-from-wsl-gap-and-local-compatibility-patch)
owns its setup and Windows kernel exception. Machine paths and authorization
stay in the live config. This connection covers Chrome only.
See [Computer Use](../computer-use/README.md#chatgpt-on-windows) for Windows desktop availability.

## Orbit status line

Orbit's moving mark follows the turn. Each effort circle represents one level in the order
Codex reports for the selected model. Orbit checks the native catalog through `model-guide`
on model or effort changes and every five minutes. It fills through the selected level
(`●●●○○○`) and shows the level name if the scale is unknown. The lightning bolt marks
fast mode. `Ctx` shows remaining context, window capacity and a minute-by-minute trend when it
changes. Codex supplies the estimated thread cost when available. The folder, branch and bolt
use Nerd Font glyphs. Git shows local ahead/behind counts (`↑↓`) and tracked changes (`●`).

Crew combines native Codex subagents (`◉`) and the displayed thread's
[Bridge workers](../agent-bridge/src/agent_bridge/guide/status.md). Native entries show the
task name (nickname or role if unavailable), configured model, that model's effort circles
and age since the child thread was created. Up to two entries appear. Input requests and
stalls take priority. Additional running workers rotate through the remaining space every
ten seconds. Counts cover other workers, including retries (`↻`), waiting (`⌁`), ready
results (`✓`), idle (`○`) and running (`●`).

Worker marks match the quotas for Codex (`◈`), Claude (`✳`), Antigravity (`✦`) and OpenCode
(`◫`). Each provider groups its accounts together, active first. Live session limits
precede the cached accounts. These include every numbered Codex login, even when
the active account and session have the same limits. The window labels are `h`
for five hours, `w` for seven days and `m` for 30 days. A pool prefix such as `G·` (Gemini)
or `3p·` applies to the adjoining windows. Each slanted cell represents a quarter of the
allowance left. Orbit reads [the shared account cache](../agent-accounts/README.md)
once a minute and checks for due refreshes in the background every five minutes.
Bold aliases mark active accounts. A lock groups accounts needing sign-in. OpenCode
shows `∅` when the current directory has no Console workspace. A `~` flags stale or
undated data, `!` a failed refresh and `?` an unknown window.
The reset countdown (`↻`) appears for live windows and cached windows at 10% or less with a known
future reset. Orbit reserves twelve columns on the right for the pet and padding. Full-screen
Codex fills each row before wrapping between fields, with up to three visible rows.
Inline mode shows the first row. The colored
layout uses Codex 0.175 or later.

After `./install.sh --apply links`, register the provider on the machine running the app server.

```sh
codex mcp add orbit-statusline -- python3 -u "$HOME/.codex/statusline.py"
```

Enable **Custom status line** in `/experimental`, restart the TUI, and open a new conversation.
In `/statusline`, choose **Choose a status line provider**, then **Orbit**. The same selection can
be set in the live `config.toml` as `status_line_provider = { server = "orbit-statusline", tool = "statusline" }`
under `[tui]`. Choose the built-in provider in `/statusline` to restore the regular footer.

Orbit adapts the Codex starter's MCP transport and replaces its renderer. [Source](https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/skills/src/assets/samples/create-statusline/assets/statusline.py) · [Apache 2.0 license](STATUSLINE-LICENSE)

## Questions and reminders

For questions, prefer the native asynchronous tool when available, following the
[shared reminder policy](../agent-baton/README.md#native-questions-and-hooks).
Background hook output waits for the next user turn when idle; the task-message
channel below can start work separately. Neither automatically answers a blocking
question. No question-cancellation hook is installed here.
[OpenAI hooks reference](https://learn.chatgpt.com/docs/hooks#run-hooks-in-the-background).

## Native integrations

Running threads can retain their old hooks after a file edit. Compare native
`hooks/list` with `threadId` against discovery with `cwds`; a
`config/batchWrite` request with `edits: []` and `reloadUserConfig: true` reloads
runtime settings without changing hook trust. Then review the changed definition
in `/hooks`. Verify the loaded command and trust status before reporting activation.

[Codex task notifications](../codex-wake/README.md) deliver native task messages to an
existing conversation from background commands, hooks and event producers.
With the trusted snapshot hooks installed, launch commands normally: host
`Stop` and `SubagentStop` handlers arrange command/worker notifications without
unsandboxing the job. Notifications include a private captured-output path.
The [parity matrix](../codex-wake/PARITY.md) separates implemented paths from
remaining gaps, and the [wait-time audit](../codex-wake/WAIT_TIMES.md) records
source-backed defaults. `codex-wake send` remains available to host producers;
`run -- COMMAND` is a fallback where delivery already works, never an allowed
sandbox escape. Bridge
uses its shared client and retains its own event and reminder policies.

Native Baton and GitHub servers use the installed `agent-baton mcp` and
`github-mcp` commands. Reload MCP configuration after installing them; the
[Baton guide](../agent-baton/README.md#commands) owns conversation isolation,
and [GitHub setup](../github/README.md) owns credentials and read-only toolsets.
The old GitHub plugin server is disabled to avoid a duplicate unauthenticated
connection. Tokens and host paths remain local.

## Cache and resuming threads

| Route | Returning to old context |
| --- | --- |
| Signed-in Codex / Work | [Announced as "cache forever"](https://x.com/thsottiaux/status/2112712984644784534): no time-based cache penalty when returning to old conversations. |
| Direct API requests | [Model-specific cache lifetimes](https://developers.openai.com/api/docs/guides/prompt-caching#cache-lifetime) still apply. |
