"""Human views of the status contract; no filesystem reads or state inference."""

from pathlib import PurePath

from agent_resources.resources import MIB

from .core import LARGE_CONTEXT, human


def pressure(host, queue):
    if host.error:
        return f"host: pressure unavailable ({host.error})"
    summary = (
        f"host: available={host.available_bytes / MIB:.0f}MiB load1={host.load1:.2f} "
        f"headroom={host.headroom_bytes / MIB:.0f}MiB "
        f"heavy_running={sum(r.state == 'running' for r in queue.requests)} "
        f"heavy_queued={sum(r.state == 'queued' for r in queue.requests)} "
        f"heavy_reserved={queue.reserved_bytes / MIB:.0f}MiB "
        f"heavy_budget={queue.budget_bytes / MIB:.0f}MiB"
    )
    if queue.paused:
        summary += f" heavy_paused=yes (paused by root: {queue.pause_reason})"
    for row in queue.requests:
        if row.state == "running":
            summary += f" | heavy={row.job or 'standalone'} need={row.need_bytes / MIB:g}MiB" + (
                " exclusive" if row.exclusive else ""
            )
    for group in host.groups:
        name = PurePath(group.id).name
        if name != "codex.slice" and group.memory_max_bytes is None and group.cpu_quota is None:
            continue
        memory = f"{group.memory_bytes / MIB:.0f}" if group.memory_bytes is not None else "unavailable"
        maximum = f"{group.memory_max_bytes / MIB:.0f}" if group.memory_max_bytes is not None else "max"
        cpu = f"{group.cpu_quota:g}" if group.cpu_quota is not None else "unavailable/unlimited"
        summary += (
            f" | {name}: memory={memory}/{maximum}MiB oom_kill={group.oom_kill} "
            f"cpu_quota={cpu} usage_usec={group.usage_usec} throttled_usec={group.throttled_usec}"
        )
    if not host.groups:
        summary += " cgroup_v2=unavailable"
    if queue.error:
        summary += f" | {queue.error}"
    return summary


def owners(snapshot):
    for owner in snapshot.owners:
        jobs = [j for j in snapshot.jobs if j.owner == owner.id and not j.retired_at]
        caps = ",".join(f"{j.name}[{job_marks(j)}]" for j in jobs)
        switches = ",".join(f"{j.name}[{switch_label(j.pending_switch)}]" for j in jobs if j.pending_switch)
        size = human(owner.size_bytes) if owner.size_bytes is not None else "unknown"
        yield (
            f"{owner.id}: jobs={owner.jobs} running={owner.running} "
            f"unanswered_urgent={owner.unanswered_urgent} size={size} "
            f"last_root_command={owner.last_root_command or 'unknown'} caps={caps}"
            + (f" pending_switches={switches}" if switches else "")
        )


def heavy_list(snapshot):
    if snapshot.heavy.paused:
        yield f"heavy: paused by root: {snapshot.heavy.pause_reason}"
    yield "ID JOB COMMAND NEED EXCLUSIVE STATE TIME ALIVE"
    for r in snapshot.heavy.requests:
        clock = "elapsed" if r.state == "running" else "wait"
        yield (
            f"{r.id} {r.job or 'standalone'} {r.command or 'unknown'} {r.need_bytes / MIB:g}MiB "
            f"{'yes' if r.exclusive else 'no'} {r.state} {clock}={r.age_seconds}s yes(kernel-lock)"
        )


def peer_message(message):
    source, target = message.source.split("/")[-1], message.target.split("/")[-1]
    return f"{source} → {target}: {message.preview or '[preview omitted]'}"


def peer_conversations(snapshot):
    for edge in snapshot.peers.edges:
        for message in snapshot.peers.recent_messages:
            if (message.source, message.target) == (edge.source, edge.target):
                yield peer_message(message)


def peer_state(job):
    if job.state in {"blocked_on_question", "waiting_for_root"} or job.unanswered_urgent:
        return "! needs root"
    if job.state in {"paused", "waiting_for_heavy", "retrying"}:
        return "◷ " + {"paused": "paused", "waiting_for_heavy": "resource queue",
                       "retrying": "retrying"}[job.state]
    if job.running:
        if job.waiting:
            target = job.waiting.peer.split("/")[-1] if job.waiting.peer else job.waiting.kind
            return f"◷ waiting on {target}"
        if job.stall.state == "stalled":
            return "! stalled"
        return "● working" + (" · tool" if job.in_flight or job.now_doing == "tool" else "")
    if job.last_outcome == "finished":
        return "✓ finished"
    return f"! {job.last_outcome}" if job.last_outcome else "○ idle"


def wake_hint(identifier):
    return f"If blocked, tell root: URGENT: Please resume {identifier}."


def peers(snapshot, caller=None):
    rows = []
    hints = []
    for job in snapshot.jobs:
        if job.retired_at:
            continue
        details = [peer_state(job)]
        if job.queued_steers:
            details.append(f"{job.queued_steers} queued")
        age = job.last_event_age_seconds
        if age is not None:
            for divisor, unit in ((86400, "d"), (3600, "h"), (60, "m"), (1, "s")):
                if age >= divisor or divisor == 1:
                    details.append(f"{age // divisor}{unit} ago")
                    break
        name = job.name + (" (you)" if job.id == caller else "")
        rows.append((name, " · ".join(details), job.backend or "unknown", job.model or "", job.title))
        if (caller and job.id != caller and job.queued_steers and not job.running
                and job.last_outcome != "unconfirmed"):
            hints.append(wake_hint(job.id))
    widths = [max(map(len, column)) for column in zip(*rows)]
    for row in rows:
        yield "  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip()
    yield from hints
    yield from peer_conversations(snapshot)


def quota(snapshot, backend=None, account=None):
    for q in snapshot.quotas:
        if backend and q.backend != backend or account and q.account != account:
            continue
        for window in q.windows:
            remaining = "unknown" if window.remaining_percent is None else f"{window.remaining_percent}%"
            yield (
                f"{q.account}\t{window.group}\t{window.limit}\t"
                f"{remaining}\t{window.resets or ''}"
            )


def label(job):
    return f"{job.name} ({job.title})" if job.title else job.name


def context_mark(job):
    """'ctx=210k' for a job whose context is worth a thought before its login or model changes."""
    tokens = job.context_tokens
    return f"ctx={round(tokens / 1000)}k" if tokens is not None and tokens > LARGE_CONTEXT else ""


def job_marks(job):
    return ",".join(filter(None, (f"memory={job.memory_cap}", f"cpu={job.cpu_cap}", context_mark(job))))


def job_status(job, *, include_resources=True):
    text = status_line(job, include_resources=include_resources)
    mark = context_mark(job) if include_resources else ""
    if job.pending_switch:
        target = switch_label(job.pending_switch)
        text += (f"; compacting before switch to {target}" if job.running
                 else f"; switch pending after runner stopped: {target}")
    return f"{text} {mark}" if mark else text


def status_line(job, *, include_resources=True):
    name = label(job)
    resources = f" memory={job.memory_cap} cpu={job.cpu_cap}" if include_resources else ""
    if not job.running:
        queue = f" · {job.queued_steers} queued" if job.queued_steers else ""
        return f"status: {name} {job.state}{queue}{resources}"
    if job.waiting or job.in_flight:
        return f"status: {name} {job.stall.reason}{resources}"
    if job.state in {"waiting_for_heavy", "paused", "blocked_on_question"}:
        return f"status: {name} {job.reason}"
    if job.state == "waiting_for_root":
        text = f"status: {name} waiting for root"
    elif job.state == "retrying" and job.retry_attempt is not None:
        text = f"status: {name} retrying {job.retry_attempt}/{job.retry_maximum}; same model"
    else:
        text = (
            f"status: {name} running, last event {job.stall.quiet_seconds // 60}m ago, "
            f"{job.message_count} messages"
        )
    if job.native_observation:
        native = job.native_observation
        description = {"thread_started": "session initialized", "prompt_accepted": "prompt accepted",
                       "message": "message", "command_start": "command started",
                       "command_end": "command ended", "step_finished": "step finished"}[native["kind"]]
        text += f"; native {description} at {native['at']}"
    elif job.started_at:
        text += "; no native event observed since the latest request"
    return text + resources


def switch_label(switch):
    return ", ".join(filter(None, (
        f"model={switch.model}" if switch.model else "",
        f"effort={switch.effort}" if switch.effort else "",
    )))


def notice(job):
    a, name = job.stall, label(job)
    if a.state == "slow":
        return f"{name}: slow, model steps take {a.recent_step_seconds}s (usually {a.usual_step_seconds}s)"
    why = "processes busy: a long command, or a spinning one?" if a.reason == "processes busy" else "stalled?"
    return f"{name}: silent for {a.quiet_seconds // 60}m while running ({why})"


def event(job, value):
    if value.kind == "compacted":
        return f"{label(job)}: compaction completed"
    if value.kind == "compact_noop":
        return f"{label(job)}: compaction was a no-op" + (f" | {value.text[:200]}" if value.text else "")
    if value.kind == "compaction_turn_completed":
        return f"{label(job)}: compaction turn completed"
    if value.kind in {"model_switch_pending", "model_switch_ready"}:
        return f"{label(job)}: {value.text}"
    return (
        f"{label(job)}: {value.kind}"
        + (f" {value.status}" if value.status else "")
        + (f" error={value.error[:200]}" if value.error else "")
        + (f" | {value.text.replace(chr(10), ' ')[:600]}" if value.text else "")
    )


def group_notice(notice):
    return f"{notice.owner}/{notice.group or '@ungrouped'}: {notice.kind} | {notice.text}"
