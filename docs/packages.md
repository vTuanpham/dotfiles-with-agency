# Packages

[← Dotfiles](../README.md) · [Setup](setup.md) · **Packages**

One folder per package; paths mirror `$HOME`. Each README states its install flow.

## Built here

| Package | Kind | Contents |
| --- | --- | --- |
| [claude](../claude/README.md) | Snapshot + live | Wake mod, hooks, native account CLI (`cswap`), skills |
| [codex](../codex/README.md), [codex-wake](../codex-wake/README.md) | Snapshot + live, uv tool | Codex preferences, hooks, skills, Orbit status line, native task notifications and the bounded condition monitor |
| [agent-bridge](../agent-bridge/README.md) | uv tool + timer + GPU launcher snapshot | Cross-harness jobs, scoped WSL GPU access, direct native session messages and daily worker cleanup |
| [agent-baton](../agent-baton/README.md) | uv tool | Human handoff: questions, secrets and approved commands |
| [agent-inbox](../agent-inbox/README.md) | uv tool + user service | Phone chat for existing root conversations |
| [agent-models](../agent-models/README.md) | uv tool + timer | Task recommendations, native effort choices, benchmark comparisons and cached policy |
| [agent-resources](../agent-resources/README.md) | uv tool | Cooperative host resource queue |
| [agent-accounts](../agent-accounts/README.md) | uv tool | Independent cached account observations |
| [agent-lab](../agent-lab/README.md) | uv tool + live skill and timer | Persistent experiment folders and provenance |
| [agent-session](../agent-session/README.md) | Library | The calling conversation's identity, shared by the tools above |
| [portlink](../portlink/README.md) | uv tool | Private preview URLs, QR codes and route expiry |
| [agents](../agents/README.md) | Live | Shared instructions, engineering skills and the feedback workflow |
| [computer-use](../computer-use/README.md) | Live skill + external driver | Cua for Windows desktop work from WSL with visible cursors and background actions |
| [opencode](../opencode/README.md) | Snapshot + live + merged plugins | Harness preferences, shared instructions, process guard and Bridge tab discovery |
| [gemini](../gemini/README.md) | Snapshot + live + merged hooks | Harness preferences, shared instructions, native hooks and the optional Linux AGY launcher |
| [systemd](../systemd/README.md) | Live + reference | User timers and service PATH |
| [tests](../tests/README.md) | Repository checks | Installer, shell and public-facing checks |

## Ordinary dotfiles

| Package | Kind | Contents |
| --- | --- | --- |
| [shell](../shell/README.md), [starship](../starship/README.md) | Live | Bash/Zsh startup, aliases, `open`, prompt and private credential include |
| [git](../git/README.md), [npm](../npm/README.md), [rtk](../rtk/README.md), [desktop](../desktop/README.md) | Snapshot | Git, npm prefix, tool and MIME preferences |
| [nvim](../nvim/README.md), [ranger](../ranger/README.md) | Snapshot | LazyVim config; inline previews |
| [ghostty](../ghostty/README.md), [windows](../windows/README.md) | Manual | Terminal integration, Windows Terminal and GhostInTheWSL configs, optional WSL disk cleanup |
| [chrome](../chrome/README.md), [github](../github/README.md) | Live + manual | Chrome extensions; GitHub CLI tools |
