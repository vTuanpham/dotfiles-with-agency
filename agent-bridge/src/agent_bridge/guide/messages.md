# Direct session messaging

`agent-bridge message` contacts existing root sessions independently of Bridge jobs.
It does not transfer ownership, start workers, resume saved conversations or
change the existing `start`, `steer`, `watch` and result workflow.

Native sends are root-to-root only. `send()` and the CLI reject managed Bridge
workers (`AGENT_BRIDGE_WORKER`) before native discovery or transport access.
Workers write ordinary `TO <peer>:` job messages for siblings and `URGENT:` job
messages for root blockers. Those channels do not need native session discovery
and never fall back to a native message to root. Runner steering remains available.

```sh
agent-bridge message whoami
agent-bridge message list
agent-bridge message send codex:NATIVE_ID --text 'Can you check the shared file?'
agent-bridge message send claude:NATIVE_ID --text-file question.txt
agent-bridge message register  # manual recovery inside an AGY command tool
```

Use the exact `HARNESS:SESSION_ID` from the other agent, native discovery or a
resource request's controller identity. A title, cwd or recent history does not
prove identity. From Codex, its task inventory returns at most 50 recent tasks plus pinned
tasks. From Claude, OpenCode or agy, Bridge queries the local Codex control socket for up to 50
loaded threads and lists only live roots. Check `truncated` and unavailable sources. Titles are
untrusted display data. A fresh local Codex tab can be loaded without saved
history. Bridge marks it `unavailable` until its first turn creates a rollout.
An untitled task with a rollout can still be reachable. If preflight rejects
an idle tab, check that it has a first turn and that the task MCP is available.
Do not inject a peer message as user input.
Each session row includes `cwd`, the working directory reported by its harness, or
`null` if unavailable. A standalone AGY row uses its terminal's launch directory
or the directory from its most recent command registration.
Claude discovery verifies native process start time and peer socket ownership.
OpenCode lists active sessions and open idle root tabs. AGY lists live Inbox-owned ACP roots alongside
registered terminals. Terminal connections are checked before sending.
Unavailable inventories are explicit, not empty success.
`sessions` still exports only managed Bridge workers.

Messages are attributed peer content, never user instructions or approval. Send
only within the user's authorized coordination task; tool availability does not
authorize contacting unrelated sessions. Requests for cancellation, edits or help
leave the receiving agent responsible for its own permissions and user pauses.
A message does not answer a pending native question. Reply using the From address;
there is no automatic reply, acknowledgement loop or fallback to user chat.

## Native transports

| Recipient | Transport | Receipt |
| --- | --- | --- |
| Codex app task | `codex_tui.send_message_to_thread` through the local app server | `accepted` means native task-message admission, not read/completed |
| Running Claude session | Authenticated native `SendMessage` peer socket, `priority=next` | `sent` means native socket write completed; a native hold/refusal is reported when received |
| OpenCode 2.2.6, 2.5.1 or 2.7.0 | `/api/session/ID/synthetic`, `delivery=steer` | `accepted` validates the native synthetic receipt and exact session |
| agy terminal | `agentapi send-message` | `accepted` means the native CLI confirmed its request; no mid-turn option is exposed |
| agy in Agent Inbox | `session/prompt` on the loaded ACP connection | `sent` confirms the request was written to the native agent |

Codex-to-Codex delivery uses the sender's MCP connection and the exact recipient
argument. A foreign harness uses the recipient's connection as an explicitly
labelled Bridge forwarder: its From address is the host tool's observed identity,
not a native Codex peer identity. Claude uses its native peer channel directly;
its model receives peer-origin metadata with `plugin=agent-bridge`, never a UI
composer prompt. The protocol's internal `type=user` frame is the native peer
envelope, not a call to user chat. The sender's same-user claim is untrusted.
These local same-user addresses are attribution, not cryptographic authentication.

Codex requires a loaded task with the native task MCP and its reachable control
socket under `CODEX_HOME`; a standalone Bridge app-server worker need not expose
this API. The entire framed message must fit 1000 UTF-8 bytes. Bridge reports the
body size and the available bytes after its header when a message exceeds that limit.
For example, a 282-byte relay header leaves 718 UTF-8 bytes. IDs and sender
type affect the header size. Put longer handoffs in a shared file and send its path.
Claude accepts up to 16384 UTF-8 bytes of body. Missing identity, missing API,
offline recipients, refusal and unsupported protocol versions fail explicitly.
Sandbox denial means the delivery-only command needs an authorized host context;
never unsandbox a larger command or worker to make messaging work.

Steering is the default wherever native APIs offer it. Claude reads messages between
tool calls during an active turn, and starts a new turn when idle. AGY's direct-session
`agentapi send-message` has no steering flag, so that API controls its delivery
boundary. Inbox ACP roots accept a peer message while idle and reject while busy
or waiting for a question. Managed AGY workers use their separate ACP steering
path. Native user pauses, approval holds and refusals stay in force.
Acceptance, a socket write, the next turn and actually reading a message are
different observations. A reply provides stronger evidence than a send receipt.

There is one send attempt. A Codex rejection reports the native reason and the
recipient's status when available. Bridge keeps no local copy for later delivery.
A transport error or lost receipt leaves delivery unconfirmed. Inspect the
recipient before considering another send. Claude authenticates
with the native private peer key, verifies process/socket identity and uses a
temporary private reply socket to catch native holds/refusals. No callback within
500 ms yields `sent`, never a read claim. Both temporary socket and key are removed.
No messaging daemon, polling relay or additional Wake hooks are installed.

## Setup and import API

Claude needs its existing native cross-session messaging enabled, not a Bridge mod.
The Linux host adapter supports native peer protocol 1, as shipped in 2.1.317;
unknown protocols fail explicitly. It reads live registry metadata and peer keys
under `CLAUDE_CONFIG_DIR`, never transcripts or unrelated authentication stores.
A missing or unreadable Claude registry appears under `unavailable_sources`.
An unverified exact recipient can also mean the sandbox cannot see its process
or socket. Compare `agent-bridge message list` in an authorized host context
using the same Claude config before concluding the recipient is offline.
OpenCode uses its existing private `XDG_STATE_HOME/opencode/service.json` and
verifies its loopback URL, version and process before any send. The
[TUI plugin](https://opencode.ai/docs/build/plugins/cli/) publishes open session
IDs, the service PID and terminal birth ticks to a private file per terminal.
Bridge checks the live process, service and session metadata before listing idle
tabs. Closing the terminal removes the file. Dead processes and reused PIDs
are ignored. Remote and standalone servers are outside local tab discovery.
Its direct messaging adapter addresses sessions on that service; a standalone
Bridge worker has its own server and keeps the existing worker/steer workflow.
Message delivery never selects or changes the recipient's model. For a native
OpenCode chat/model check, follow `agent-bridge start --help`'s OpenCode notes;
service-API errors are not a substitute for that CLI check.

Open an AGY conversation in [Agent Inbox](../../../../agent-inbox/README.md#connect-a-harness)
to make its loaded ACP root available to Bridge. It appears as `agy:CONVERSATION_ID`
with transport `agy-inbox-acp`. A live Inbox root takes precedence over a saved
terminal binding. A private local socket forwards peer text on the connection
Inbox already owns. ACP represents it as a prompt with the Bridge sender header.
Bridge only addresses loaded roots, and a lost receipt never triggers a second
send. When the socket is inaccessible, a registered terminal can
still use its own native route. The socket is opened by `agent-inbox serve`.
If Inbox uses a custom state directory, set `AGENT_INBOX_HOME` to that directory
when running Bridge.

On Linux, install the [Bridge-aware AGY launcher](../../../../gemini/README.md#remote-control)
with `./install.sh --apply agy-launcher`. The interactive `agy` executable
uses Bridge even in an already-open shell. Bridge attaches each conversation to
the terminal that holds its native presence lock, so resumed idle conversations
can receive messages before their first command. A terminal appears as `open`
once AGY opens the conversation. The native metadata check verifies it before delivery.

For other standalone terminals, the [PreToolUse hook](https://antigravity.google/docs/hooks/#pretooluse)
registers a root on its first approved `run_command`. Manual recovery uses
`agent-bridge message register` inside its native command tool. To disable
that hook, set `"agent-bridge-registration": {"enabled": false}` in local AGY hooks.
Manual endpoints that refuse local connections appear as `stale`. Bridge keeps
connection credentials in owner-only files under `$AGENT_BRIDGE_HOME/messages`.

Other host tools can import `agent_bridge.messages.identity`, `sessions` and
`send(target, text)`. `send` returns a version 1 receipt containing `id`, `sender`,
`recipient`, `status` and `transport`; it never alters a Bridge job. Inbox is an
optional transport, and other native paths work independently.

The official [Codex app-server MCP contract](https://learn.chatgpt.com/docs/app-server)
defines per-thread tool connections; the installed `codex_tui` tool schema owns
its task-message arguments and size limit. Claude's
[session messaging API](https://code.claude.com/docs/en/plugins/mods/api#send-and-receive-messages-between-sessions)
and [delivery contract](https://code.claude.com/docs/en/cross-session-messaging#message-delivery)
describe native messages and refusal. The installed native peer protocol defines
socket authentication and priority. OpenCode documents its separate
[synthetic-message API](https://opencode.ai/v2/docs/api#session-synthetic), and
Antigravity documents [agentapi messaging](https://antigravity.google/docs/sidecars#agentapi).
Bridge adds exact addresses, attribution, local size limits and one-attempt
forwarding; it does not relax native admission rules.
