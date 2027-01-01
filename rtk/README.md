# rtk

[← Packages](../README.md#packages) · **Snapshot** · `./install.sh --apply snapshots`

The user config for [RTK](https://github.com/rtk-ai/rtk), the proxy that filters shell
command output before it reaches an agent.

- `.config/rtk/config.toml`: tracking and history settings.
- `.config/rtk/filters.toml`: user-global output filters; a project's own `.rtk/filters.toml` takes
  precedence over these.

Codex calls the native `rtk hook codex` adapter as a `PreToolUse` hook. Its rewrite
output includes the decision required by [Codex's hook contract](https://learn.chatgpt.com/docs/hooks#pretooluse).
`install.sh --apply hooks` replaces the former managed `rtk hook claude` Bash
entry; custom hook commands stay intact. Claude's
[live wrapper](../claude/.claude/hooks/README.md#rtk-and-auto-review) skips rewriting
in auto/plan modes so the classifier reviews the command that runs; use explicit
`rtk` commands there. Other known permission modes use the native hook. The shell
startup test needs `rtk` on PATH. There is no scripted install: install it by hand.

The `uvx-progress` filter removes UVX setup progress, preserving tool output,
package changes, errors and exit status. It does not filter Baton answers,
Bridge events or protocol JSON. After reviewing and copying the snapshot to the
live config, run `rtk trust --yes` locally. Trust hashes stay outside Git.
Use `rtk uvx ...` for standalone UV-managed tools; repository commands stay
`uv run` with the existing RTK filters.

## Exact output and shell quoting

`rtk bypass` (legacy alias `rtk proxy`) sends raw output and increases model input
tokens and cost. Use a command-specific filter, then `summary`/`err`/`test` for
other commands. Reserve bypass for byte-exact protocols or demonstrated filter
breakage. Full file/instruction reads use `rtk read --level none`; bound ordinary
reads and recover elided details before resorting to raw output.

### Read windows

Use either `--head-lines` or `--tail-lines` per `rtk read` call. RTK 1.1.0 and
1.2.0 reject both together with a misleading missing-file error; the local patch
below restores the argument-usage error. For both ends,
read once and slice the returned lines in the tool orchestrator.

### Pipelines, chains and substitutions

RTK's display output is for the agent, not input to another program. Keep native
commands inside data flows; filter only the final display boundary. Otherwise
shortened paths, omitted rows or added headings can change a later search, count
or parser. This applies to pipelines, command/process substitutions and redirected
file/protocol output, including when they appear inside a longer command chain.

```sh
# With the native hook: write the pipeline normally; RTK rewrites only its tail.
find ~/.claude/projects -type f -name '*.jsonl' | rg dotfiles

# Without a hook: filter the complete pipeline once, after its internal work.
rtk summary bash -o pipefail -c 'rg --files --hidden ~/.claude/projects | rg dotfiles'

# Keep substitutions and file contents exact; compress the displayed result later.
count=$(find . -type f | wc -l)
find . -type f > inventory.txt
```

Do not write `rtk find ... | rg ...` or `rtk rg ... | jq ...` when the next stage
needs the original records. A whole-chain wrapper must keep the original shell,
quoting, redirections, operator order and exit status; use `pipefail` when any
failed pipeline stage should fail the command. `&&`, `||` and `;` may join ordinary
display commands as well as pipelines; they do not make every command a data source.

RTK 1.1's native rewrite engine already leaves pipeline producers native, rewrites
only a supported final stage, preserves chain operators, and declines command
substitutions and file redirects. No additional rewrite hook is installed here.
The checks below exercise these boundaries through the real Claude hook, including
unsupported final stages and short-circuit exit status.

A recorded `rtk summary` invocation stripped the
quoting from `awk 'NR>=80'`, leaving a `>=80` redirect and a stray `=80` file.
Prefer a read tool for line ranges; recover omitted output with `rtk recall` or
a focused read. Shell quoting alone is not a reason to bypass filtering.

### Local fixes (RTK 1.4.0)

[summary-results.patch](patches/summary-results.patch) applies to the official
[v1.4.0 source](https://github.com/rtk-ai/rtk/tree/v1.4.0). It identifies test
results from runner records, preserves their reported counts, and retains failed
test output. A jq `test(...)` expression, a `test_*.py` filename, or a passing
test title containing "failed" no longer creates a test result or failure.
The same fix removes build-summary guesses based on command arguments or filenames.
The patches carry RTK's [Apache-2.0 license](patches/LICENSE).

[command-boundaries.patch](patches/command-boundaries.patch) passes stdin to a
command wrapped by `summary` and keeps invalid `read` arguments in RTK's parser
instead of trying to launch an external `read` program. Exit status is preserved.

[output-recovery.patch](patches/output-recovery.patch) makes `summary` attach
RTK's private recovery hint whenever it shortens output, including successful
commands. With recovery disabled or unavailable, it shows the original output.
`test` shows the original failure when it cannot identify the test runner
(for example, with `/usr/bin/time -v`) or cannot store recovery output.

[git-commit.patch](patches/git-commit.patch) labels the file summary from
`git add` as staged and prints the exit code before a rejected commit's diagnostics.

Apply `patch -p1 < /path/to/dotfiles-with-agency/rtk/patches/summary-results.patch`
in a clean RTK v1.4.0 checkout, then apply `command-boundaries.patch`,
`output-recovery.patch` and `git-commit.patch` the same way.
Build its normal release with Rust 1.91 or later:
`cargo build --locked --release --bin rtk -j 2`, through host resource admission.
Validate with the built binary first on PATH using this repository's filter
checks below, then replace the user-local binary. Snapshot installation does not
manage that binary; rerun these checks after an RTK upgrade.

Use the printed `rtk recall HASH` to retrieve a diagnostic. The snapshot uses
SQLite recovery. On an existing installation, switch with `rtk config recall sqlite`.
For workspace-write sessions, set `retriever.database_path` in the live config to
`recall.db` inside a private directory under the sandbox's writable temp root.
Both RTK commands and `rtk recall` use that store. Temp cleanup can remove old
captures, so save diagnostics you need to keep separately.
For a command whose output must be retained byte for byte, capture its native
streams to a scratch file before applying a display filter.

For an admitted background job, put RTK inside
[`agent-resources run`](../agent-resources/src/agent_resources/guide.md#host-admission-and-pressure).
This keeps terminal interrupts attached to the admitted workload.

## Learning and filter patterns

`rtk --help` owns current dispatch. RTK 1.1's `rtk uv run ...` preserves the UV
environment while routing supported tools to their own filters. Existing
`filters.toml` regex rules handle repeated output noise; keep versions, failures,
diagnostics and exit status, with positive and negative fixtures.

`rtk learn` mines Claude Code's error/correction history; `rtk discover` finds
missed filtering opportunities in that history. They do not audit Codex sessions.
Start with a bounded project/date range and repeated, high-confidence findings.
Review candidates before applying a targeted fix. Do not run `--write-rules` in
public dotfiles: generated commands and paths are private state, not shared rules.

`rtk pipeline test` validates loaded engine pipelines; `rtk methods list` shows
their lossiness/recovery contracts. `pipeline explain` establishes which hooks
the installed harness supports. Codex cannot replace results in PostToolUse, so
installing an after-tool pipeline alone does not compress native tool output.
No LLM proxy, delegated compression task or additional engine hook is configured
here. CLI filters remain the shared route across harnesses.

## Checks

Run `python3 -B tests/test_rtk_filters.py` from the repo root to check the inline
fixtures and real dispatch/exit status in an isolated config. RTK's verifier
currently reads project filters, not global ones, so an empty global verify run
is not proof that a filter passed. The test copies this snapshot into its own
temporary project and keeps its trust state there.
