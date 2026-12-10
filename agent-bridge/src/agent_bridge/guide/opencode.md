# OpenCode backend

- **Models**: `model-guide models --backend opencode --json` reports the connected service's model IDs and published variants. It is inventory, not a standalone-session or entitlement check: test a non-free model with `opencode run --standalone -m MODEL` first (see Native chat verification), and expect a Cerebras/Google/Groq model whose key lives in an environment variable to fail in a worker with "Model unavailable" until that name is opted in with `AGENT_BRIDGE_PASS_ENV`. Use the lowest variant that suits a probe; a variant list is not a default. Preserve the full requested model ID; `model-guide read subscriptions` owns free variants versus Go allowances.
- **Effort**: effort selects OpenCode's model variant (`provider/model#<effort>`); omission uses the native default. Bridge reads the resolved model and variant from the session's assistant message for status and Wake. An unknown variant fails the turn with "Variant unavailable".
- **Privacy**: the free tier is limited to the zero-retention allowlist described in `model-guide read subscriptions`; read it when the choice depends on plan or retention terms. The bridge refuses any other free model and any start without `--model`. Other providers (OpenCode Go, Cerebras, Groq) follow their own terms.
- **Sandbox**: every turn requires `bwrap`. The filesystem is read-only except the cwd and writable roots in workspace-write mode. OpenCode data stays in the job directory. Read-only workers deny `edit`, `shell`, `webfetch` and `websearch`.
- **Steers** use the worker's private OpenCode server and reach an active turn at its next safe step boundary. Bridge records delivery only after the message appears in native history. `--queue` keeps a message for the next turn. Interrupt signals the active turn's process group; stop ends the runner. An unconfirmed receipt is reconciled using the same message ID on resume.
- **Sessions**: each turn uses a private OpenCode server inside the job's sandbox and resource scope. Later turns reuse the stored session ID.
- **Compact**: `agent-bridge compact <job>` starts the native compaction API for an idle session and waits for its completion or failure event. It keeps queued steers for a later resume.

## Permissions and forms

When OpenCode asks for a permission or a form response, Bridge wakes the root
and leaves the request pending in the running turn. List the native inputs with
`agent-bridge input JOB`. For a permission, reply with `agent-bridge input JOB ID
--once`, `--always`, or `--deny`. `--always` saves OpenCode's listed patterns in
the job's private data. For a form, follow the field keys and options from the
list and use `--answer '{"field":"value"}'` or `--deny` to cancel it.

Workspace-write workers ask before using `websearch` or `webfetch` by default.
Use `--allow` or `--deny` on `start` or `resume` with `ACTION` or `ACTION(PATTERN)`.
Each supplied list replaces that job's previous list of the same kind. Denials
take precedence over approvals. [OpenCode permission rules](https://opencode.ai/docs/permissions)

A launch grant of `--allow websearch` also accepts OpenCode's first-use provider
form when needed. OpenCode then sends queries through its available search
providers. [OpenCode provider selection](https://opencode.ai/docs/websearch#selection)

## Native chat verification

For a requested OpenCode chat/model test, launch the native CLI with the requested
variant, for example:

```sh
opencode run --standalone -m opencode/deepseek-v4.1-flash-free 'Reply only OK; do not use tools.'
```

Bridge's worker runner also uses an isolated native server. A background-service API
probe tests a different execution context; its quota/auth error does not prove
that the native CLI or free variant is unavailable. Check the matching CLI
before changing providers or models. Direct session messaging still uses the
native messaging APIs described in `agent-bridge guide messages`.
