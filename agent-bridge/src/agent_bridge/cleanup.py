"""Owner-preserving daily cleanup. A scan never takes over a root session."""

import json
import os
import re
import subprocess
import sys
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone

from . import acknowledgements, core, owner_binding, retirement, status, waiting
from .status_inputs import EventLog, read_job, timestamp, unanswered

INACTIVITY = timedelta(days=14)


def live_roots(backend):
    from . import agy_messages, claude_messages, inbox_messages, messages, opencode_messages

    if backend == "codex":
        data = messages.loaded_codex_sessions()
        if data["truncated"] or data["unavailable_sources"]:
            raise RuntimeError("incomplete Codex inventory")
        rows = data["sessions"]
    elif backend == "agy":
        rows = agy_messages.sessions() + inbox_messages.sessions()
    elif backend == "claude":
        rows = claude_messages.sessions()
    else:
        rows = opencode_messages.sessions()
    return {row["address"] for row in rows if row.get("status") != "stale"}


def eligible(job, state, now, archived):
    cutoff = (now - INACTIVITY).timestamp()
    if any((job / path).is_symlink() for path in ("out", "out/wt", "steer", "prompt.md", "live.jsonl")):
        return False
    if (job / "out/wt").exists() and not (job / "out/wt/.git").exists():
        return False
    if (state.get("inflight") or state.get("activeTurnId") or state.get("retry")
            or state.get("pendingSwitch") or waiting.declared(job, state)):
        return False
    name = f"{job.parent.name}/{job.name}"
    retired = state.get("retiredAt")
    if retired and (not retirement.purge_due(state, now) or (name, retired) not in archived):
        return False
    log = job / "live.jsonl"
    queued = list((job / "steer").glob("[0-9]*.md"))
    if retired and not queued:
        return True
    if not log.is_file() or (job.parent / "ack.json").is_symlink():
        return False
    errors = []
    history = EventLog(name, "")
    history.read(job, errors)
    # The status reader tolerates malformed lines. Deletion needs a complete history.
    with log.open("rb") as stream:
        if len(history.rows) != sum(1 for _ in stream):
            return False
    if (errors or history.offset != log.stat().st_size or acknowledgements.pending(job)
            or unanswered(job, [row for row, _ in history.rows], ignore_queue=True)):
        return False
    events = [event for _, event in history.rows]
    if not events or status.last_outcome(state, events) != "finished":
        return False
    if any(not event.at or timestamp(event.at) > cutoff for event in events):
        return False
    # A peer could enqueue after the recipient exited. Never expire a root's request this way.
    roots = {row.get("file") for row, _ in history.rows if row["kind"] == "root_steer"}
    for path in queued:
        if (path.name in roots or path.is_symlink() or not path.is_file()
                or path.stat().st_mtime > cutoff or path.with_suffix(".queue").exists()):
            return False
        with path.open("rb") as stream:
            if not re.match(rb"\[from [A-Za-z0-9_.-]+\] ", stream.read(256)):
                return False
    return True


def owner_active(job, state, cutoff):
    if status.runner_source(job, state):
        return True
    return not state.get("retiredAt") and any(
        path.exists() and path.stat().st_mtime > cutoff for path in (job / "state.json", job / "live.jsonl")
    )


def sweep(jobs, archive, read_report, apply):
    if os.environ.get(core.WORKER_FLAG):
        raise RuntimeError("only a root can run cleanup")
    now = datetime.now(timezone.utc)
    cutoff = (now - INACTIVITY).timestamp()
    archived = set()
    if archive.exists():
        with archive.open() as stream:
            for line in stream:
                row = json.loads(line)
                if isinstance(row.get("final"), str):
                    archived.add((row["job"], row.get("retiredAt")))
    live = {}
    count = 0
    for owner in sorted(jobs.glob("*")):
        if owner.is_symlink() or not owner.is_dir():
            continue
        try:
            with owner_binding.locked(owner) if apply else nullcontext():
                data = owner_binding.read(owner)
                if status.active_watch(owner) or data.get("at") and timestamp(data["at"]) > cutoff:
                    continue
                if binding := owner_binding.known(data):
                    backend = binding["backend"]
                    if backend not in live:
                        live[backend] = None
                        live[backend] = live_roots(backend)
                    if live[backend] is None or f"{backend}:{binding['session_id']}" in live[backend]:
                        continue
                states = [(p.parent, read_job(p.parent, jobs)) for p in sorted(owner.glob("*/state.json"))]
                if any(owner_active(j, s, cutoff) for j, s in states):
                    continue
                for job, state in states:
                    try:
                        if not eligible(job, state, now, archived):
                            continue
                        if not state.get("retiredAt") and not read_report(job).strip():
                            continue
                        retirement.clean_worktree(job)
                        if apply:
                            print(retirement.retire(job, archive, read_report, purge=True))
                        else:
                            print(f"would purge {owner.name}/{job.name}")
                        count += 1
                    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                        print(f"kept {owner.name}/{job.name}: {exc}", file=sys.stderr)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            print(f"skipped {owner.name}: {exc}", file=sys.stderr)
    print(f"{count} jobs {'purged' if apply else 'eligible'}")
