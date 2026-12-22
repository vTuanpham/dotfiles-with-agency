# agy backend (Antigravity CLI)

- Read `model-guide models --backend agy` for the models, but pass Bridge the base model and the level separately: `agy models` fuses the level into the name (`gemini-3.8-flash-low`) while an ACP session offers `gemini-3.8-flash` plus `--effort low|medium|high`, and rejects the fused name. A rejected model's error lists what the session offers; use task evidence and actual account constraints for selection. Native inventory is distinct from Bridge's existing GPT-OSS policy exclusion.
- Quota observations retain native bucket IDs, window periods, reset times and reported model membership. A provider group name, equal percentages or matching resets do not establish shared membership or model access.
- `agy-auth` owns account inventory and sign-in. Each worker receives a private copy
  of the current CLI login. A worker refresh updates the registry only when its
  original snapshot still matches. If both copies refresh independently, the next
  resume or idle steer uses the current CLI login and keeps the conversation.
  If a previous steer failed at startup, use `agent-bridge resume OWNER/JOB` to
  deliver the queued message once. Check the queue before sending it again.
- Bridge reads the selected thinking level from the native ACP session configuration.
- **Compact**: `agent-bridge compact <job>` resumes an idle session, discovers ACP's compact command and confirms a new native checkpoint before reporting success.
- Bridge requests `read_file(*)` under [AGY's native rules](https://antigravity.google/docs/permissions/#cli-fine-grained-permissions).
  Read-only workers should use native file reads. A [job-local hook](https://antigravity.google/docs/hooks#pretooluse)
  rejects edits and shell commands before ACP approval so the review can continue.
  Explicit `--allow 'command(...)'` rules keep native command handling.
- Workspace-write workers run commands in AGY's terminal sandbox. Bridge refreshes
  native grants on every launch, including idle resumes after roots change.
  Native edit tools must target the cwd, a writable root or an explicit absolute
  file grant. Bridge checks both the requested path and its resolved destination,
  following [T3 Code's workspace checks](https://github.com/pingdotgg/t3code/blob/main/packages/provider-acp/src/server/clientPolicy.ts).
  AGY 1.5.30 accepted an outside temporary file in a probe without that check.
  Shell access remains subject to AGY's own sandbox.
- `agent-bridge input JOB` shows remaining time and the native request. A read
  may be approved once when AGY offers it and the job has no explicit deny rules.
  Bridge can recover details from a matching active tool ID. Command approvals
  do not establish sandbox scope and are declined. Have the coordinator handle
  the check or resume with a narrower instruction. A denied action followed by
  `end_turn` reports `denied`. Bridge keeps the default ACP mode.
- Bridge uses AGY's [ACP steering](https://antigravity.google/docs/ide/extensions/acp/) to send a prompt during an active turn. `--queue` holds it for the next turn. A matching echo or the prompt's native completion confirms delivery, including when a later tool denial ends the turn. If delivery is still uncertain after a disconnect or cancellation, inspect the session before retrying. Interrupt ends the active turn. Conversation state is isolated per job and removed with the job.
- Quota out: change the current account with `agy-auth` before resuming the worker. Before that, the runner reads its own login's cached quota every two minutes and asks `agent-accounts` to refresh it (at most about every ten), then raises `quota_pressure` for a window that covers the worker's model: by AGY's reported model set when it gives one, otherwise by the group's name, since `/usage` names its groups ("Gemini Models", "Claude and GPT models") without listing models. A worker on a `gemini-*`, `claude-*` or `gpt-*` model matches a group naming that family; any other model matches nothing. The warning says when the match was inferred from a name. Readings are as coarse as the refresh.
- Waiting costs quota: agy backgrounds long commands and repeated polling can spend model requests. The runner checks the native transcript when available and raises an urgent `quota_burn` after sustained requests without streamed activity. Briefs should keep agy workers off long benchmarks; the runner tells them to hand such a command to the coordinator and end the turn.
