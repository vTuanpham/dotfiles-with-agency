# Host admission and pressure

Use `agent-resources run --mem SIZE -- <command>`
only for model inference/benchmarks, dataset download/extraction, full test
suites, long-lived local servers/headless browsers, or commands expected to use
more than about 1 GiB or several cores for more than a minute.
Do not wrap worker runners, git, edits, reads, lint, type checks or targeted tests.
Everything else runs directly; commands are never automatically wrapped.
Declare the expected peak with `--mem` (for example `1GiB` or `2500MiB`, as shown
in the queue). Short forms such as `1G` and `2500M` use the same binary units. Add
`--exclusive` only for timing measurements, never for test suites. Fitting jobs
run concurrently. Wrap a compound job with `agent-resources run --mem 1G -- sh -c '...'`.
Never detach the command (`&`, `nohup`, `setsid`, `disown`, self-daemonizing):
the wrapper must stay the command's own process for its whole lifetime, servers
included. Do not nest wrappers. Do not hold your turn on it either: start any run
that may queue or last more than a short wait as the harness's native background
job (a background shell or yielded terminal), keep working, and collect it through
the harness's completion notice. A blocking tool call holds back coordinator steers
until it returns.
Waiting for a slot is normal, never a blocker or progress message to send. Report
only a holder shown dead while still blocked or a wait exceeding 30 minutes,
excluding time paused by root. A root pause is normal; wait for resume. If a request
stays at the queue head for five unpaused minutes, no heavy command is running, and
its need still exceeds live free headroom, it exits with a clear error so a background
job can report the blocker instead of waiting indefinitely.
Bridge workers report such blockers to their own root with an ordinary `URGENT:`
job message. Native `agent-bridge message send` is root-to-root only; the root
coordinates with another request's root when needed. Workers never relay sibling
traffic through root; use ordinary `TO <peer>:` job messages without native discovery.

```sh
agent-resources run --mem 1G -- uv run pytest
agent-resources run --mem 2500M --exclusive -- ./benchmark
agent-resources list
agent-resources list --json --owner claude:SESSION_ID
```

In a native terminal, launch `agent-resources run` as the outer foreground
command. Put output filters inside the admitted command, for example
`agent-resources run --mem 2G -- rtk test -- uv run pytest`. An outer wrapper
such as `rtk summary` can receive Ctrl+C while the admitted job continues in
its own process group. If that happens, use `agent-resources list` and cancel
the exact running request through the owning root.

The admission line includes the same `request=` ID used by `list` and
`cancel`. Match that ID to the controller's stop message when investigating
exit 143. Admission replaces the wrapper with the command. Exit status alone
cannot identify who sent a signal.

Claude Code can ask permission for a wrapped command even in auto mode. A chat
reply does not answer its permission prompt. For recurring project commands, the
user can select “Yes, and don't ask again” at that prompt; Claude stores the
resulting rule in project-local settings. Keep approvals specific to the commands
the user intends to permit. See [Claude Code settings](https://code.claude.com/docs/en/settings).

## Queue controls

To withdraw your own queued command, copy the ID after `request=` from the
wait message and run `agent-resources cancel <id>`. A Bridge worker can also
use `agent-resources cancel "$AGENT_RESOURCES_JOB"` if the job has one request.
If the command has already started, ask root to stop it.

Worker cancellation requires the same known controller, Bridge job and native
child identity as the original request, with at least a job or a child ID.
An attribution label alone grants no control. Older labeled requests without
the submitting worker's identity need root. Admission and cancellation share
the queue lock, so a worker can never signal a command that started first.

Root controls the full queue:

```sh
agent-resources list
agent-resources cancel <id>
agent-resources cancel <owner>/<job>
agent-resources pause --reason "reviewing host load"
agent-resources resume
```

Workers can read `list --json --owner <exact-controller-identity>` for their own
controller's request rows. Global listing, pause and resume require root.
`list` shows each live request's id, owning job, executable basename (never arguments), declared need,
exclusivity, running/queued/cancelling state, wait/elapsed time and kernel-lock
liveness. Dead unlocked records and their control metadata are removed on scan.
`list --json` emits schema version 1; `--owner` filters its request rows by exact
controller identity while admission totals remain host-wide. `run --agent-id ID`
or `AGENT_RESOURCES_AGENT_ID=ID agent-resources run ...` labels a wrapped local
command with its native agent loop. The label does not measure or cap the model
loop; `--mem` remains an admission estimate.
Actual per-command memory use/cap is attributable only when the command has its
own readable cgroup scope. Shared or inherited cgroup readings are not
per-command measurements.
Queued rows also show position, the current admission reason, reserved/budget/free
memory and `waiting_behind` (later queued requests, including ones that may backfill).
Reasons identify an earlier selected or blocking request by ID. These are fresh
snapshots using the caller's limits and environment. A blocked waiter reports
its own pressure or memory gate in the reason, including the limiting slice
and usable memory when the caller sees a different budget. A finite CPU quota needs a one-second usage sample,
outside the queue lock. Unavailable host readings leave requests visible with an
explicit diagnostic, rather than reporting readiness.
An id identifies one request, not the worker job. `cancel` also accepts an exact
`owner/job`, but refuses if that job has multiple requests; use a listed id.

Cancelling a queued request prevents admission; on its next poll (normally one
second) the waiting command prints `cancelled while queued; exit=125`
on stderr and exits **125**. That code is reserved for queue cancellation; normal
command exit codes still pass through and could themselves be 125. Cancelling a
running request sends **SIGTERM**, then **SIGKILL after five seconds** if still
alive. New commands have their own process group, so foreground children are
stopped too and the worker runner continues. Running commands retain their
normal signal exit status. A process that escapes its process group by
daemonizing is unsupported; keep servers attached to the wrapper.

If the waiting wrapper receives an external `SIGTERM`, it prints that the
workload did not start, releases its queue entry and preserves signal exit
status (usually **143** in a shell). The signal does not identify its source.

To stop a running request, use the owning root session on the host so `/proc`
can see holder processes. Cancellation verifies the inherited request descriptor
and checks process start times before escalation. It never signals a worker
runner's process group.

`pause` admits no new heavy commands; running commands and ordinary unwrapped
work continue. The default reason is `maintenance`; reasons are at most 200
characters without control characters. Waiters print `paused by root: <reason>`
and `owners`/`watch` show the pause. Pause time is excluded from the 30-minute
wait report threshold, including waits spanning multiple pauses. Repeating pause
can update its reason without resetting its clock. Pause persists across a root
or waiter crash until explicit `agent-resources resume`; a dead process is not an implicit
resume. Private control files use atomic replacement, and orphaned per-request
files are cleaned using the kernel lock rather than PID guesses.

## Admission

The queue is shared across owners, working directories and harnesses of the same
Unix user on one Linux host. It uses `/tmp/agent-resources-<uid>` (0700), not
the job directory or a harness's HOME. OpenCode mounts this directory through its
private `/tmp`; sandbox restrictions otherwise remain in force. Other users and
machines have separate queues. `AGENT_RESOURCES_HOME` can relocate it; every
participant must use the same local filesystem directory. Do not delete it while
commands are active or waiting.

A short flock protects admission. Every request holds its own flock, inherited
across exec into the command. Each running request reserves its declared need.
Exit, SIGKILL or an OOM kill releases the lock and reservation; the next scan
discards unlocked request files without PID-based stale-lock guesses.
Command stdio, signals and exit status pass through. An application that explicitly
closes inherited descriptors can drop its lock early; keep such an application
under a shell that waits for it (`sh -c 'app'`). Detaching or daemonizing outside
the wrapper is unsupported; a native harness background job is not detaching. This is cooperative admission, not sandbox enforcement.

Each private `.request` file next to `gate.lock` records job name, executable
basename (no command arguments), start time, PID and PID namespace. Host PID is
recorded directly when known; a host-side `owners`/`watch` scan resolves a
namespaced holder and updates its record. Before that scan, or when host process
visibility is unavailable, it says `host_pid=unavailable` instead of guessing.
Cancellation can also resolve a visible holder when its recorded host namespace
is wrong, but only if its namespace, local PID and inherited request descriptor
uniquely match.
The matching `.request.need` file (0600) stores declared need, exclusivity,
queue time and optional job cap. Missing or malformed request metadata stops
admission rather than guessing a reservation.
Wait messages show queue position, every holder's job/command and declared need, elapsed time and
`alive=yes (kernel lock)`, normally every thirty seconds. Kernel lock checks work
across separate PID namespaces. Unlocked holder records are dead/stale and removed;
if admission is still blocked, the waiter reports the dead holder. No holder
record is trusted as proof of liveness without its lock.

Admission requires enough shared memory and headroom. The resource reader checks
`/proc/meminfo` (`MemAvailable`), `/proc/loadavg` (one-minute load), and the
cgroup v2 membership in `/proc/self/cgroup`. It reads `memory.current`,
`memory.max`, `memory.events`, `cpu.max` and `cpu.stat` along the inherited
hierarchy, including the worker's job scope and configured shared slice. A root
outside that slice also reads its standard user-manager path when present.
`AGENT_RESOURCES_SLICE` defaults to `agent.slice`; Bridge selects its existing
`codex.slice` explicitly for its workers.
Live shared headroom is the minimum of host `MemAvailable` and
`memory.max - memory.current` plus clean inactive file cache for each finite
ancestor and the shared slice, minus
the safety floor. The caller's smaller job scope does not reduce this shared
headroom; that scope still enforces its cap on the command. Without a shared
slice, inherited cgroups and host readings determine the headroom. The cache
estimate subtracts dirty and writeback bytes from `memory.stat`'s `inactive_file`,
floors at zero and never exceeds current usage. Missing stats give no credit.
Missing controllers are labelled unavailable; malformed or unreadable discovered
budgets stop admission. With no cgroup v2 membership, admission uses host readings.

Admit a request only when the sum of **all running declared needs plus its need**
fits shared capacity (the tightest host total/ancestor limit) minus the safety
floor, and **its new need alone** fits live shared headroom after that floor.
Running memory is already reflected in `MemAvailable`/`memory.current` and is not
subtracted again from live free memory. Status shows `heavy_reserved` and the
capacity-based `heavy_budget`; wait messages also show live `free`. A need larger
than shared capacity minus the floor is rejected immediately. A head request that
remains larger than live free headroom for five unpaused minutes with no running
holder exits with an error; temporary pressure may recover during that grace period.

Omitting `--mem` reserves **1 GiB**. It matches the heavy-work threshold and
avoids charging every unannotated test suite for an entire worker scope. It is a
default estimate, not a measured peak: declare larger needs for model/data work.
Memory sizes use positive bytes or binary units, including exact fractions
such as `1.5GiB`. This declaration neither allocates memory nor changes cgroup caps.

Size repeat runs from representative peak measurements, not a copied brief's
blanket estimate. `list` shows current command-group RSS beside each running
reservation (`rss_bytes` in JSON); shared pages may count twice, and missing or
changing process identity leaves it unavailable. Current RSS does not establish
the peak, so admission retains the declaration. For a completed measurement,
`/usr/bin/time -v COMMAND ...` reports maximum per-process RSS including waited
children, not simultaneous process-tree memory; use a dedicated cgroup's
`memory.peak` for parallel workloads. Keep the measurement output with the run
and leave headroom for the next workload. Small I/O or short numeric scripts
run directly unless their measured size or sustained CPU use warrants admission.

The oldest fitting request normally goes first. If the head does not fit, the
first smaller request that fits may backfill. After the head has waited **five
minutes**, no more jobs may backfill until it can start. Already-running jobs
continue; the five-minute bound limits new overtaking, not their runtime.
An exclusive request is also a FIFO barrier: jobs behind it cannot backfill past
it. It starts only with no other heavy jobs running and excludes all heavy
admissions until it exits. It does not stop ordinary unwrapped commands.

The first cgroup CPU sample takes one second. Admission then waits while a
limited shared ancestor uses at least 80% of its quota over the sampling interval, or
its throttled-period count increases. Host load remains a separate gate: host
load cannot reliably be attributed to a slice. No cgroups, limits or slice
drop-ins are modified by admission.

| Environment setting | Default | Purpose |
| --- | --- | --- |
| `AGENT_RESOURCES_SLOTS` | Unset: no job-count cap | Optional positive hard cap in addition to memory admission. |
| `AGENT_RESOURCES_MIN_AVAILABLE_MIB` | Existing floor: larger of 1024 MiB and 20% of the smallest host/inherited memory capacity | Reserve memory before admitting more work. `0` disables the reserve. |
| `AGENT_RESOURCES_MAX_LOAD` | 80% of logical CPU count | Leave host scheduling headroom; positive finite values only. |

Set these in the root environment before launching workers so they inherit a
consistent policy. If live requests have different explicit caps, the tightest
cap applies; unset requests do not impose a count limit. Queue position,
memory needs/budget, holders and the wait reason go to stderr on change (at most every five seconds), with
a reminder every thirty seconds. Cancellation while waiting releases the request.

These reserve and CPU thresholds are conservative starting policies, not a
measured guarantee for arbitrary workloads. A single command can still exceed
its budget after admission. Confirm them with representative peak working sets,
queue times, slice OOM counters and repeated benchmark timings on the real host
before relying on declared estimates or increasing concurrency. A process can
grow beyond its declaration; kernel cgroup caps remain the final defense.
Use `--exclusive` for benchmark timing isolation. A memory estimate alone cannot
prevent CPU contention; test suites must not request exclusivity.
Light commands must run directly rather than joining this queue.

## Existing limits and optional caps

Bridge workers already inherit their job scope and slice caps. Their children
stay in those cgroups. Heavy keeps that membership: it never moves a constrained
worker into an unrelated scope to apply another cap. With `--memory-max-mib`, an
inherited cap at least as strict already satisfies the request; a request to
tighten it fails before the command runs. Changing live job or
slice limits is a separate root decision.

For an invocation without inherited memory caps or its configured shared slice, the
flag attempts a systemd user scope with `MemoryMax`. A bounded no-op probe checks
the same properties first. Absent systemd, an inaccessible user bus (including
WSL configurations), or an unsupported scope causes an error before the command runs.
The real command is never retried after a scope launch failure. On systemd
versions with argument expansion, expansion is disabled to preserve literal
arguments. No new cap is enabled by default: a safe working set cannot be guessed
for both model servers and test suites.

Bridge consumes these measurements in its own `owners`/`watch` views. Its integration
owns job attribution, OOM history and wake policy; this tool never acknowledges
agent events or resumes a conversation.

## Why this design

[GNU Parallel](https://www.gnu.org/software/parallel/man.html) combines job
counts with `--load` and `--memfree`; its memory policy can kill and requeue the
youngest job below half the threshold. This queue borrows admission gates, without
killing or replaying potentially stateful worker commands.
[GNU make `-l`](https://www.gnu.org/software/make/manual/html_node/Parallel.html)
also delays new recipes under load, but permits a first job; this queue waits even
for the first heavy job when the host or slice lacks headroom.

The [kernel cgroup v2 contract](https://docs.kernel.org/admin-guide/cgroup-v2.html)
defines inherited, hierarchical limits, `memory.events` OOM counts and CPU quota
statistics. [systemd resource control](https://www.freedesktop.org/software/systemd/man/latest/systemd.resource-control.html)
recommends `MemoryHigh` for normal control and `MemoryMax` as the last defense;
limits are separate from admission. [systemd-run](https://www.freedesktop.org/software/systemd/man/latest/systemd-run.html)
scope mode preserves the caller's environment and runs synchronously.
[WSL supports systemd](https://learn.microsoft.com/en-us/windows/wsl/systemd),
but that does not establish user-bus availability inside a worker sandbox.

[nice](https://man7.org/linux/man-pages/man1/nice.1.html) and
[ionice](https://man7.org/linux/man-pages/man1/ionice.1.html) change scheduling
priority; they neither reserve memory nor exclude competing benchmarks. Existing
worker niceness stays in place. No additional scheduler or dependency is needed.
