# agy backend (Antigravity CLI)

- Read `model-guide models --backend agy` for the models, but pass Bridge the base model and the level separately: `agy models` fuses the level into the name (`gemini-3.8-flash-low`) while an ACP session offers `gemini-3.8-flash` plus `--effort low|medium|high`, and rejects the fused name. A rejected model's error lists what the session offers; use task evidence and actual account constraints for selection. Native inventory is distinct from Bridge's existing GPT-OSS policy exclusion.
- Quota observations retain native bucket IDs, window periods, reset times and reported model membership. A provider group name, equal percentages or matching resets do not establish shared membership or model access.
- `agy-auth` owns account inventory and sign-in. A worker uses the current CLI account. Each worker receives its own private credential. Refreshed credentials return to the registry only if the original registry snapshot is unchanged.
- Bridge reads the selected thinking level from the native ACP session configuration.
- **Compact**: `agent-bridge compact <job>` resumes an idle session, discovers ACP's compact command and confirms a new native checkpoint before reporting success.
- Bridge requests reads anywhere, workspace-write for the cwd plus writable roots, and commands in AGY's terminal sandbox with no network. Read-only workers use a [job-local pre-tool hook](https://antigravity.google/docs/hooks#pretooluse) to refuse shell commands and file edits at the tool level so the review can continue. Explicit `--allow 'command(...)'` rules keep native command handling.
  - Additional access is requested through AGY's allow rules; its native contract gives deny rules precedence.
  - `input` handles ACP forms and can approve a read once when AGY offers that
    choice and the worker has no explicit deny rules. Bridge declines other
    approval requests. An `end_turn` after a declined action reports `denied`.
    In native CLI 1.5.9 probes, default ACP
    requested approval despite matching allow or deny rules. ACP `auto` ran a
    command and wrote a file despite explicit deny rules; `--process-per-session`
    did not fix the command denial. The ordinary headless CLI enforced the same
    command denial. Earlier `accept-edits` + `proceed-in-sandbox` probes also
    bypassed command denials. Bridge keeps its default approval handling; changing
    ACP modes does not repair rule enforcement. These observations differ from
    [AGY's permission contract](https://antigravity.google/docs/permissions/#cli-fine-grained-permissions).
- Bridge uses AGY's [ACP steering](https://antigravity.google/docs/ide/extensions/acp/) to send a prompt during an active turn. `--queue` holds it for the next turn. A matching echo or the prompt's native completion confirms delivery, including when a later tool denial ends the turn. If delivery is still uncertain after a disconnect or cancellation, inspect the session before retrying. Interrupt ends the active turn. Conversation state is isolated per job and removed with the job.
- Quota out: change the current account with `agy-auth` before resuming the worker. Before that, the runner reads its own login's cached quota every two minutes and asks `agent-accounts` to refresh it (at most about every ten), then raises `quota_pressure` for a window that covers the worker's model: by AGY's reported model set when it gives one, otherwise by the group's name, since `/usage` names its groups ("Gemini Models", "Claude and GPT models") without listing models. A worker on a `gemini-*`, `claude-*` or `gpt-*` model matches a group naming that family; any other model matches nothing. The warning says when the match was inferred from a name. Readings are as coarse as the refresh.
- Waiting costs quota: agy backgrounds long commands and repeated polling can spend model requests. The runner checks the native transcript when available and raises an urgent `quota_burn` after sustained requests without streamed activity. Briefs should keep agy workers off long benchmarks; the runner tells them to hand such a command to the coordinator and end the turn.
