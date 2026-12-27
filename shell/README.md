# shell

[← Packages](../README.md#packages) · **Live** · `./install.sh --apply links` links the startup files listed in the installer into `$HOME`

Bash and Zsh startup.

| File | Owns |
| --- | --- |
| `.zshenv`, `.zprofile`, `.zshrc` | Zsh startup, in Zsh's native order; `.zshrc` is the interactive part |
| `.bash_profile`, `.profile`, `.bashrc`, `.bash_logout` | Bash startup; `.bash_profile` reads `.profile` |
| `.config/shell/env.sh` | Shared environment and PATH for both shells; sources the private `~/.config/shell/secrets.local.sh` when it exists |
| `.config/shell/aliases.sh` | Shared interactive shortcuts, Ranger's directory-return function and [AGY Remote Control startup](../gemini/README.md#remote-control) |
| `.local/bin/open` | Open files and URLs using Linux and Windows application defaults |
| `.local/libexec/agent-process-guard.py` | Shared shell-process correctness hook |
| `.cuda_paths` | CUDA paths, sourced by the environment file |

<img src="docs/startup.svg" alt="Zsh reads .zshenv, then .zprofile for login shells and .zshrc for interactive shells. Bash reads .bash_profile, which reads .profile, which reads .bashrc for interactive shells. Login and interactive files read the shared env.sh, and interactive files also read aliases.sh." width="100%">

## Shortcuts

Shared shortcuts preserve arguments: `ga path...` stages explicit paths, and
`py` runs Python through UV. `pir` is only for requirements-based projects with
an existing UV environment; projects with a lock use `uv sync` instead. Package
managers own their caches; no generic cache-deletion shortcut is installed.

## Opening files

`open path/to/file` accepts multiple files, folders and URLs. In WSL, common images,
audio, video, PDFs, office documents and archives use their Windows default app.
Folders open in Explorer. Text and source files opened from a terminal use `VISUAL`
or `EDITOR`, with `vi` as the default. URLs, HTML, and other files use the Linux
[desktop associations](../desktop/README.md) through `gio open`. Run `gio open FILE`
to choose the Linux association for a file that normally opens in Windows.

Install with `./install.sh --apply links`. Windows handoff uses `powershell.exe` and
`wslpath` from WSL. [Ranger](../ranger/README.md) uses the same opener for media.

## Agent process matching

`agent-process-guard.py` is linked under `~/.local/libexec`. Native hooks invoke
it automatically before command execution:

| Harness | Integration | Setup |
| --- | --- | --- |
| Claude | Bash `PreToolUse` | `./install.sh --apply links hooks` |
| Codex | Bash `PreToolUse` | Same; trust new hooks through `/hooks` |
| Antigravity | `run_command` `PreToolUse` | Same; named hooks in `~/.gemini/config/hooks.json` |
| OpenCode 2.2.2+ | `execute.before` plugin for `shell` | `./install.sh --apply links`; global plugin discovery |

Reload the harness after setup; Antigravity's `/hooks` lists loaded hooks. Agents
do not invoke the helper themselves. It rejects actual `pgrep`/`pkill` full-command matches
unless they exclude ancestors (`-A` / `--ignore-ancestors`). The guard never
executes or rewrites submitted commands, approves requests or signals processes;
the agent gets a correction before the tool call. Exact-name queries and explicit
PID operations stay available.

```sh
pgrep -x worker                 # exact executable name
pgrep -A -f 'python worker.py'   # full command, excluding the invoking ancestry
kill -TERM "$owned_pid"         # verify the PID belongs to the intended task first
```

The guard finds `shfmt` on PATH or at `~/.local/bin/shfmt` for hooks with
a limited PATH. Ubuntu's 3.4.3 package omits the
outer file tag, so the guard also recognizes its standard-input statement list.
Chains, loops, substitutions and common static wrappers are inspected. Quoted
examples and log searches remain data. Dynamic commands and externally read scripts
are outside this mistake guard; it is not a sandbox or authorization boundary.
If the parser is unavailable, simple literal `rg` and `grep` searches still
work, including quoted patterns and chains of searches. Unverified process
commands and unsupported syntax get a PID-based alternative.

Ancestor exclusion depends on the procps version: check `pgrep --version` and
`pgrep --help` before using it. Where unavailable, use exact names or owned PIDs.
Tests: `python3 -B tests/test_process_guard.py`; parser fixtures never execute the
commands, and a modern-procps smoke test signals only its own disposable child.
`bun test tests/test_process_guard_plugin.test.js` exercises OpenCode's adapter
with the same helper. Hook decisions follow each harness's native denial contract;
Antigravity's `allow` only defers to its normal permission policy.

Contracts: [Antigravity hooks](https://antigravity.google/docs/hooks),
[OpenCode server plugins](https://opencode.ai/v2/docs/build/plugins/server/) and
[plugin discovery](https://opencode.ai/v2/docs/plugins#discover).

## Output from commands that start daemons

A client can exit while its daemon still holds an inherited output pipe open.
A reader waiting for EOF then looks hung even though the client finished. ADB
startup from WSL has exhibited this; stopping a shared server is not a safe way
to release a capture. Check the client separately from its background server.

For an authorized Windows ADB startup, capture both streams to private regular
files, bound the client, and filter the files after it exits:

```sh
(
    umask 077
    capture_dir=$(mktemp -d) || exit
    timeout --kill-after=5s 20s adb.exe start-server >"$capture_dir/stdout" 2>"$capture_dir/stderr"
    client_status=$?
    rtk read --level none "$capture_dir/stdout"
    rtk read --level none "$capture_dir/stderr" >&2
    exit "$client_status"
)
```

Run subsequent bounded client diagnostics separately. Keep the exit status and
stderr; do not replace a failure with an empty successful result. Timeout does
not establish that a Windows process or its descendants stopped: inspect exact
task-owned processes before cleanup. Retain the private capture only as needed.
This avoids waiting for pipe EOF; it does not repair ADB handle inheritance.
Current [ADB startup source](https://android.googlesource.com/platform/packages/modules/adb/+/refs/heads/main/adb.cpp)
already guards standard handles against inheritance, so the observed hang alone
does not prove a current ADB or RTK defect. See also Microsoft's
[handle inheritance contract](https://learn.microsoft.com/en-us/windows/win32/procthread/inheritance).

## Credentials

Put credentials in `~/.config/shell/secrets.local.sh`, outside the repository:
mode `0600` for the file, `0700` for its directory. Both shells source it through
`env.sh`; it is an ordinary shell file, with no separate dotenv parser. Provision
it separately through encrypted transfer or a password manager. It is excluded
from Git, not encrypted. See [chezmoi's guidance](https://www.chezmoi.io/user-guide/setup/)
for the general dotfile-management approach.

Original startup-file backups stay outside Git under
`${XDG_STATE_HOME:-$HOME/.local/state}/backups/shell/`, with owner-only permissions.

## Startup behavior

`shell/.config/shell/env.sh` owns shared environment/PATH setup and the private
credential include. `aliases.sh` owns shared interactive shortcuts and Ranger's
directory-return function. `.bashrc` and `.zshrc` own only their shell's
interactive behavior. Login setup follows the shells' native startup order:
`.bash_profile` reads `.profile`, while Zsh reads `.zprofile`.

Inherited Windows/WSL and virtual-environment paths remain in PATH. Neovim
manages its Mason tools inside the editor. Shell startup removes an inherited
Mason entry so editor-installed tools cannot override command-line tools.
Startup adds local paths once and stays silent in the current directory. The
installed autocomplete plugin owns Zsh's `compinit`; `.zshenv` prevents Ubuntu's
global duplicate initialization. Syntax highlighting loads after the first
prompt's deferred autocomplete widget setup through a one-shot Zsh `precmd`
hook. This follows the requirement to load highlighting after widget creation
without placeholder widgets or changes to either installed plugin. See the
[highlighting instructions](https://github.com/zsh-users/zsh-syntax-highlighting/blob/master/INSTALL.md)
and [Zsh's public hook API](https://zsh.sourceforge.io/Doc/Release/User-Contributions.html#Manipulating-Hook-Functions).

Zsh pre-resolves `getent` for `compaudit` and uses `command -v` for prompt
discovery. Uncached lookups through Zsh's `commands` table can otherwise scan
every inherited Windows PATH directory during startup. Completion security
audits and normal command completion remain enabled; PATH entries are retained.

## Node and NVM

Bash loads NVM on the first `nvm` command with its documented `--no-use` option, preserving the inherited
Node executable: `~/.local/bin/{node,npm,npx}` link to the newest NVM install
(`./install.sh --apply npm` creates or re-points them), so tool installers can't
silently replace the Node on PATH. Node uses Ubuntu's updated CA store through `--use-openssl-ca`
until installed runtimes include the emergency CA blocklist; restart existing
Node processes to apply it. npm's global prefix is `~/.npm-global` (`NPM_CONFIG_PREFIX` here and in
[`~/.npmrc`](../npm/README.md)), independent of the Node version. NVM's manual
version switching is incompatible with that prefix; resolve the prefix before
using `nvm use`, as described in [NVM's documentation](https://github.com/nvm-sh/nvm).

## Dependencies and checks

Needs Zsh autocomplete and syntax highlighting under `~/.local/share/zsh/plugins/`,
Starship, Ranger and `rtk` on PATH. Install each tool's OCI/Bun/Grok completions
through that tool. Check syntax without sourcing credentials:

```sh
zsh -n shell/.zshrc
bash -n shell/.bashrc
```

From the repository root, `python3 -B tests/test_shell_startup.py` checks quiet
startup, inherited paths, the working directory and tool resolution.

## Python profiling in WSL

With Linux `kernel.yama.ptrace_scope=1`, start a disposable fixture through
the sampler so the profiler owns the child process:

```sh
profile=$(mktemp --suffix=.svg)
py-spy record -o "$profile" -- python fixture.py
```

For an existing service, use its application timings or another profiling
interface it exposes. Keep the host ptrace policy in place.
[py-spy usage](https://github.com/benfred/py-spy#usage) · [Linux Yama policy](https://docs.kernel.org/admin-guide/LSM/Yama.html#ptrace-scope)

## Tool data locations

Shared shell environment sets Go's workspace to `~/.local/share/go` and module
cache to `~/.cache/go/mod`, using its supported `GOPATH` and `GOMODCACHE` options.
The compiler installation remains separate. Gensim downloads use `~/.cache/gensim`
through `GENSIM_DATA_DIR`; NLTK datasets use `~/.local/share/nltk_data` through
`NLTK_DATA`. These data/dependency directories are outside dotfiles. Retired NLP
datasets are not included here; old coursework may require downloading them again.

Zsh plugin checkouts are application data, separate from the startup configuration
tracked here. Keep their existing versions during a directory migration and update
both `.zshrc` and `.zshenv` references together. See the
[XDG directory specification](https://specifications.freedesktop.org/basedir/latest/),
[Go module-cache documentation](https://go.dev/ref/mod#module-cache),
[Gensim downloader](https://radimrehurek.com/gensim/downloader.html), and
[NLTK data documentation](https://www.nltk.org/data).

Snap's `~/snap` and Oracle CLI's `~/lib/oracle-cli` and `~/bin` are their managed
installation defaults. Keep those paths unless migrating through the owning tool.
Use npm, Bun and uv's cache-cleaning commands for their caches; cache cleanup can
require downloads later. Job artifacts and saved sessions need a separate retention
decision rather than deletion based only on directory name or size.
