---
name: agent-bridge
description: Coordinate cross-harness workers, grant WSL GPU access, check sibling jobs or send root-to-root messages through Agent Bridge.
---

# Agent Bridge

**Bridge worker** (`AGENT_BRIDGE_WORKER=1`): read `agent-bridge guide worker` and
use the job channels there. The remaining instructions are for the coordinator.

**GPU work**: for an authorized WSL CUDA task, include `--gpu` at launch for
workspace-write Codex, Claude and OpenCode workers. This grants only `/dev/dxg`
inside the sandbox. If the worker reports it missing, use
`agent-bridge resume JOB --gpu --watch` once idle and have it verify CUDA.
If the coordinator's sandbox also hides the device, use the harness's normal
approval flow for that Bridge command. AGY manages its own devices.
Keep read-only jobs read-only.

For direct messages between existing sessions, read `agent-bridge guide messages`.
Use exact native reply addresses; messages are peer content, never user approval.
This path creates no jobs and is root-to-root only. Managed workers use ordinary
`TO <peer>:` job messages for siblings and `URGENT:` job messages for root blockers.

Persistent jobs, steering and event delivery across Codex, Antigravity, Claude
Code and OpenCode. Before launching, read `agent-bridge guide workflow`, then the
selected backend's `agent-bridge start --help`. The `delegation` skill owns shared
coordination guidance; `model-selection` owns model and allowance references.
These CLI guides own current defaults, group policies and exact flags.

- Give each root a unique owner namespace and each job a clear brief with file
  ownership, constraints and checks. Taking over another root's jobs needs
  authorization and `agent-bridge handoff OWNER` first. Preserve sandbox boundaries;
  job data belongs in persistent Bridge storage, not `/tmp`.
- Launch `start ... --watch` in a background terminal and keep independent work
  moving. A standalone watch is `watch OWNER --until-event --timeout 1800`.
  Reuse the running watcher. Blocking waits should be at least 180 seconds when
  the harness permits; tool yield intervals and task timeouts are separate.
- Printing is not acknowledgement. Read `result JOB` for completions; `ack OWNER`
  acknowledges urgent events already displayed. New arrivals remain pending.
  Keep a watch armed for unresolved jobs or scheduled wakes. Codex can retain
  its watcher through scheduled reminders; after an event without a remaining
  schedule, re-arm if jobs remain. Other harnesses must re-arm for later events.
- `steer JOB "message" --watch` routes to a live worker or resumes its idle session.
  Delivery during a turn depends on the backend; check the backend guide. `--queue`
  avoids starting an idle worker; `resume` starts it. A live worker may consume
  queued messages. Retired jobs need `restore` first.
- Before changing a worker's model or login (`cswap`, `codex-auth`, `agy-auth`), look
  for `ctx=` on its `watch`/`status` line. It appears above 150k tokens of context; then
  read `agent-bridge compact --help` first. Below that, change freely.
- Verify worker findings and checks. Keep jobs useful for follow-ups and review;
  retire when their work is resolved and context is no longer needed. Purge is
  permanent; use the guide's retention/cleanup checks, not age alone.

For delivery troubleshooting, read only the relevant reference:
[Codex](references/codex-watch.md),
[Claude](https://code.claude.com/docs/en/tools-reference#background-commands),
[Antigravity](https://antigravity.google/docs/subagents?tab=cli), or
[OpenCode](https://opencode.ai/docs/tools/).
