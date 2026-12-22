"""Root-only inspection, pause and cancellation of cooperative heavy requests."""

import json
import os
import signal
import sys
import time

from . import heavy, resources
from .identity import identity, native_attribution

TERM_GRACE = 5


def request_id(path):
    return path.stem.rsplit("-", 1)[-1][:12]


def require_root(json_owner=None):
    if os.environ.get("AGENT_RESOURCES_WORKER") or native_attribution()[1] is not None:
        if json_owner is not None and json_owner == identity():
            return
        raise RuntimeError(
            "delegated workers cannot control the heavy queue or inspect other owners; "
            "ask the root"
        )


def listing(json_output=False, owner=None):
    require_root(owner if json_output else None)
    if owner is not None and (not owner or len(owner) > 400
                              or any(c.isspace() or not c.isprintable() for c in owner)):
        raise ValueError("invalid controller identity filter")
    folder = heavy.prepare()
    unavailable = None
    try:
        host = heavy.pressure()
        if any(group.cpus is not None for group in host.shared_groups):
            time.sleep(1)  # Sample quota use outside the queue lock, as admission does.
            host = heavy.pressure(host)
        policy = heavy.limits(host)
    except (OSError, ValueError) as error:
        unavailable = f"admission diagnostics unavailable: {error}"
    with heavy.gate(folder):
        paused = heavy.pause_state(folder)
        if paused["reason"] is not None and not json_output:
            print(f"paused by root: {paused['reason']}")
        now = time.monotonic_ns()
        rows = heavy.entries(folder)
        active = [(path, row) for path, row in rows if row["running"] or not row["control"]["cancelled"]]
        waiting = [path for path, row in active if not row["running"]]
        reserved = sum(row["need"] for _, row in active if row["running"])
        budget = free = None
        selected = pressure_reason = None
        queue_reason = unavailable or ""
        memory = "budget=unavailable free=unavailable"
        if unavailable is None:
            budget = max(0, host.shared_capacity - policy.available)
            free = max(0, host.shared_headroom - policy.available)
            selected, reserved, _, queue_reason = heavy.choose(active, budget, policy.slots, now, free)
            pressure_reason = heavy.wait_reason(host, policy, shared=True)
            memory = (f"reserved={reserved / heavy.MIB:g}MiB budget={budget / heavy.MIB:g}MiB "
                      f"free={free / heavy.MIB:g}MiB")
        if paused["reason"] is not None:
            selected, queue_reason = None, f"paused by root: {paused['reason']}"
        snapshot_rows = []
        for path, row in rows:
            state = "running" if row["running"] else "queued"
            if row["control"]["cancelled"]:
                state = "cancelling"
            visible = owner is None or row.get("owner") == owner
            rss = holder_memory(path, row) if row["running"] and visible else None
            elapsed = (now - row["started_ns"] if row["running"] else heavy.waited_ns(row, paused, now))
            label = "elapsed" if row["running"] else "wait"
            detail = ""
            position = waiting_behind = reason = None
            if state == "queued":
                position = waiting.index(path)
                if unavailable is not None:
                    reason = unavailable
                else:
                    reason = queue_reason
                    if selected == path and not pressure_reason:
                        reason = "eligible under current snapshot"
                    elif selected is not None and selected != path:
                        reason = f"waiting for {request_id(selected)}; {queue_reason}"
                    elif position:
                        reason = f"behind {request_id(waiting[0])}; {queue_reason}"
                    if pressure_reason:
                        reason += f"; {pressure_reason}"
                    if row["need"] > free:
                        reason += "; need exceeds live free memory"
                    if reserved + row["need"] > budget:
                        reason += "; declared needs exceed shared budget"
                    blocked = heavy.read_state(heavy.wait_path(path))
                    if blocked and paused["reason"] is None:
                        if not isinstance(blocked, str) or not blocked.isprintable():
                            raise ValueError("invalid wait diagnostic")
                        prefix = "" if selected == path else f"{reason}; "
                        reason = f"{prefix}waiter reported {blocked}"
                waiting_behind = len(waiting) - position - 1
                if not json_output:
                    detail = (f" position={position + 1}/{len(waiting)} reason={json.dumps(reason)} "
                              f"{memory} waiting_behind={waiting_behind}")
            if json_output:
                if owner is None or row.get("owner") == owner:
                    snapshot_rows.append({
                        "id": request_id(path),
                        "owner": row.get("owner"),
                        "agent_id": row.get("agent_id"),
                        "job": row["job"] or None,
                        "command": row["command"],
                        "state": state,
                        "running": row["running"],
                        "need_bytes": row["need"],
                        "rss_bytes": rss,
                        "exclusive": row["exclusive"],
                        "wait_seconds": max(0, elapsed) // 10**9 if state == "queued" else None,
                        "elapsed_seconds": max(0, elapsed) // 10**9 if state == "running" else None,
                        "queue_position": position + 1 if position is not None else None,
                        "queue_length": len(waiting),
                        "reason": reason,
                        "reserved_bytes": reserved,
                        "budget_bytes": budget,
                        "free_bytes": free,
                        "waiting_behind": waiting_behind,
                    })
            else:
                if row["running"]:
                    detail += f" rss={rss / heavy.MIB:g}MiB" if rss is not None else " rss=unavailable"
                print(f"{request_id(path)} {row['job'] or '-'} {row['command']} "
                      f"{row['need'] / heavy.MIB:g}MiB {'yes' if row['exclusive'] else 'no'} "
                      f"{state} {label}={max(0, elapsed) // 10**9}s yes(kernel-lock){detail}")
        if json_output:
            print(json.dumps({
                "schema_version": 1,
                "paused": paused["reason"],
                "admission": {
                    "reserved_bytes": reserved,
                    "budget_bytes": budget,
                    "free_bytes": free,
                    "unavailable": unavailable,
                },
                "requests": snapshot_rows,
            }, separators=(",", ":")))


def pause(reason):
    require_root()
    if not reason or len(reason) > 200 or any(ord(c) < 32 or ord(c) == 127 for c in reason):
        raise ValueError("pause reason must be 1–200 characters without control characters")
    folder = heavy.prepare()
    with heavy.gate(folder):
        heavy.entries(folder)
        state = heavy.pause_state(folder)
        if state["since_ns"] is None:
            state["since_ns"] = time.monotonic_ns()
        state["reason"] = reason
        heavy.write_state(folder / "pause.json", state)
    print(f"heavy: paused by root: {reason}; running commands continue")


def resume():
    require_root()
    folder = heavy.prepare()
    with heavy.gate(folder):
        state = heavy.pause_state(folder)
        state["total_ns"] = heavy.pause_clock(state, time.monotonic_ns())
        state.update(reason=None, since_ns=None)
        heavy.write_state(folder / "pause.json", state)
    print("heavy: admissions resumed")


def process_has_request(pid, path):
    """Check the actual inherited descriptor, not a possibly reused recorded PID."""
    expected = path.stat()
    for descriptor in (heavy.PROC / str(pid) / "fd").glob("*"):
        try:
            actual = descriptor.stat()
            if (actual.st_dev, actual.st_ino) == (expected.st_dev, expected.st_ino):
                return True
        except OSError:
            continue
    return False


def visible_holder(row, path):
    """Resolve a namespace-local holder only when its inherited request descriptor matches."""
    matches = []
    for process in heavy.PROC.glob("[0-9]*"):
        try:
            if os.readlink(process / "ns/pid") != row["namespace"]:
                continue
            lines = (process / "status").read_text().splitlines()
            if not any(line.startswith("NSpid:") and int(line.split()[-1]) == row["pid"]
                       for line in lines):
                continue
            pid = int(process.name)
            if process_has_request(pid, path):
                matches.append(pid)
        except (OSError, ValueError, IndexError):
            continue
    return matches[0] if len(matches) == 1 else None


def group_members(pgid, only_pid=None):
    members = {}
    processes = [heavy.PROC / str(only_pid)] if only_pid is not None else heavy.PROC.glob("[0-9]*")
    for process in processes:
        try:
            fields = (process / "stat").read_text().rpartition(")")[2].split()
            if (pgid is None or int(fields[2]) == pgid) and fields[0] != "Z":
                members[int(process.name)] = fields[19]  # starttime distinguishes recycled PIDs
        except (OSError, ValueError, IndexError):
            continue
    return members


def holder_memory(path, row):
    """Attribute RSS only to a verified holder and a stable process-group snapshot."""
    try:
        namespace = os.readlink(heavy.PROC / "self/ns/pid")
        pid = row.get("pid") if row.get("namespace") == namespace else row.get("host_pid")
        if type(pid) is not int or pid < 1 or not process_has_request(pid, path):
            return None
        grouped = row["control"]["group"]
        members = group_members(pid) if grouped else group_members(None, only_pid=pid)
        if pid not in members:
            return None
        value = resources.resident_memory(members)
        current = group_members(pid) if grouped else group_members(None, only_pid=pid)
        return value if current == members and process_has_request(pid, path) else None
    except (OSError, ValueError):
        return None


def cancel(target):
    require_root()
    folder = heavy.prepare()
    with heavy.gate(folder):
        matches = [(path, row) for path, row in heavy.entries(folder)
                   if target in (request_id(path), path.stem, row.get("job"))]
        if len(matches) != 1:
            raise ValueError("ambiguous heavy request; use an id from heavy list" if matches
                             else "no live heavy request matches; use heavy list")
        selected, request = matches[0]
    if request["owner"] is not None and request["owner"] != identity():
        raise RuntimeError("request belongs to a different root session")
    _cancel_request(folder, target, selected)


def _cancel_request(folder, target, selected):
    with heavy.gate(folder):
        matches = [(path, row) for path, row in heavy.entries(folder)
                   if path == selected and target in (request_id(path), path.stem, row.get("job"))]
        if len(matches) != 1:
            raise RuntimeError("heavy request changed before cancellation; refresh heavy list")
        path, row = matches[0]
        if row["owner"] is not None and row["owner"] != identity():
            raise RuntimeError("request belongs to a different root session")
        control = row["control"]
        if not row["running"]:
            control["cancelled"] = True
            heavy.write_state(heavy.control_path(path), control)
            print(f"heavy: cancelled queued request {request_id(path)}; waiter exits {heavy.CANCELLED_EXIT}")
            return
        namespace = os.readlink(heavy.PROC / "self/ns/pid")
        pid = row.get("pid") if row.get("namespace") == namespace else heavy.resolve_host_pid(row)
        recorded_pid = pid
        if pid is None or not process_has_request(pid, path):
            pid = visible_holder(row, path)
        if pid is None:
            if recorded_pid is not None:
                raise RuntimeError("holder identity changed; no signal sent; refresh heavy list")
            raise RuntimeError("holder PID is not visible here; run cancellation from the host root harness")
        # Verify the inherited descriptor; never signal the worker's process group.
        if not process_has_request(pid, path):
            raise RuntimeError("holder identity changed; no signal sent; refresh heavy list")
        grouped = control["group"] and os.getpgid(pid) == pid
        members = group_members(pid) if grouped else group_members(None, only_pid=pid)
        if not members:
            raise RuntimeError("holder exited during cancellation; refresh heavy list")
        control["cancelled"] = True
        heavy.write_state(heavy.control_path(path), control)
        send = os.killpg if grouped else os.kill
        try:
            send(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    print(f"heavy: stopping running request {request_id(path)} (SIGTERM; {TERM_GRACE}s grace)",
          file=sys.stderr, flush=True)
    deadline = time.monotonic() + TERM_GRACE
    while True:
        current = group_members(pid) if grouped else group_members(None, only_pid=pid)
        if not any(current.get(p) == birth for p, birth in members.items()):
            break  # the original process/group is gone; never signal a recycled id
        members.update(current)
        if time.monotonic() >= deadline:
            try:
                send(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            break
        time.sleep(0.1)
    deadline = time.monotonic() + 2
    while True:
        with heavy.gate(folder):
            remaining = any(p == path for p, _ in heavy.entries(folder))
        if not remaining:
            break
        if time.monotonic() >= deadline:
            raise RuntimeError("stop signals sent but request still holds its lock; inspect heavy list")
        time.sleep(0.05)
    print(f"heavy: cancelled running request {request_id(path)}")
