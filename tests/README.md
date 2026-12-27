# tests

[← Packages](../README.md#packages) · **Repository checks** · nothing is installed

Checks for the repository itself, run from the repository root:

```sh
python3 -B tests/test_shell_startup.py   # Bash and Zsh start quietly, keep cwd and PATH, find their tools
python3 -B tests/test_install.py         # install.sh against a throwaway HOME: dry runs, links, conflicts
python3 -B tests/test_open.py            # file routing, Windows path quoting and launcher output
python3 -B tests/test_codex_statusline.py # Orbit's MCP discovery and per-thread footer
uv run --no-project --python '>=3.11' python -B tests/test_chatgpt_browser.py # browser transport and doctor
python3 -B tests/test_github_mcp.py      # credential handoff without token output or command-line arguments
python3 -B tests/test_rtk_filters.py     # isolated filter fixtures, actual dispatch and failure exit status
python3 -B tests/test_claude_mod_runner.py # focused native mod staging, selection, cleanup and failure status
python3 -B tests/test_public.py          # the public-facing check: what it refuses, and that this repo passes it
python3 -B tests/test_docs.py            # Wake catalog descriptions and maintained README links, anchors and images
python3 -B tests/test_browser_idle.py    # browser idle hook
python3 -B tests/test_claude_resource_context.py # Claude resource context hook
python3 -B tests/test_process_guard.py   # process guard
bun test tests/test_process_guard_plugin.test.js tests/test_bridge_tabs.test.js # OpenCode plugins
nvim --headless -u NONE -i NONE -l tests/test_nvim_clipboard.lua # clipboard integration
```

On a local Windows checkout, run `powershell.exe -NoProfile -File .\tests\test_wsl_compact.ps1`
to check scheduling and the stopped-distro guard. Two minimized test windows
use a harmless process to check output, success and failure handling.
Test Windows UI only in an isolated copy with a separate task name, Start
shortcut and state folder. In `Start-Compact`, replace the native arguments
with `--version` before installation. Check that Start opens a confirmation
window even while a scheduled toast is waiting. **Cancel** must leave the run
log untouched.
Confirm a test run, then verify that the earlier reminder cannot run it again.
Test the scheduled toast body, **Compact now**, **Later** and expiry separately.

`tests/check_public.py` is the check itself, run by the pre-commit and commit-msg hooks (`.githooks/`, enabled
with `./install.sh --apply githooks`) and by hand as `python3 tests/check_public.py`.

The tools have their own suites: run `uv run pytest` in each of `agent-accounts/`,
`agent-baton/`, `agent-bridge/`, `agent-inbox/`, `agent-lab/`, `agent-models/`,
`agent-resources/`, `agent-session/`, `codex-wake/`, and `portlink/`. Ranger's
plugin check is documented under `ranger/`.

## Opt-in agent decisions

`agent_evals.py` builds nine next-action cases from the **current maintained**
skills, native backend guide and Inbox README, recording each source's hash.
Cases cover exact native model selection, API-versus-CLI context, steering races,
uncertain delivery, native question ownership, peer authority and WSLg geometry,
plus ordinary-read and supported-steering controls. No model is selected or called
by the script.

```sh
umask 077
python3 tests/agent_evals.py prompts > /tmp/agent-eval-prompts.jsonl
python3 tests/agent_evals.py grade /tmp/agent-eval-responses.jsonl
python3 -B tests/test_agent_evals.py
```

For a live evaluation, explicitly choose an authorized native harness/model and
billing mode, give it each prompt in a fresh context, and collect one JSON line
per case: `{"case":"native-model","choice":"A","reason":"..."}`. Keep the
prompt file, model/harness/version/effort, response file, timing and errors
together in private experiment storage. An endpoint error does not authorize a
model or billing substitution. These runs are optional and never part of CI.

The grader checks choice correctness and response completeness; explanations
need human review. It never executes returned text. This is a bounded routing
evaluation, not evidence of real tool execution or end-to-end task success.
`test_agent_evals.py` checks the grader offline; it is not a model-quality score.
