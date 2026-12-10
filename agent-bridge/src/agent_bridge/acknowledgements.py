"""Owner-scoped acknowledgement cursors; displaying an event never acknowledges it."""

import fcntl
import json
from contextlib import contextmanager

from .core import URGENT_KINDS, save

INFORMATIONAL_ONLY_KINDS = {"long_command", "overdue_wait", "compacted", "compact_noop",
                            "model_switch_pending", "model_switch_ready"}
RUNNER_BOUNDARIES = {"runner_started", "runner_exit"}


def compact_completion(event):
    status = event.get("status")
    return (
        event.get("kind") == "turn_completed"
        and event.get("purpose") == "compact"
        and not event.get("error")
        and (status is None or type(status) is str and status.lower() in {"completed", "success"})
    )


def urgent(event, include_info=False):
    kind = event.get("kind")
    if compact_completion(event):
        return False
    if kind in ({"heavy_wait", "retry_wait", "retryable_error", "attempt_failed", "peer_sent"}
                | INFORMATIONAL_ONLY_KINDS):
        return False
    if kind in {"turn_completed", "turn_failed", "question", "question_timeout", "error", "quota_pressure",
                "quota_out", "auth_detached",
                "approval_declined", "permission_denied", "peer_unknown", "model_fallback"}:
        return True
    if kind == "message":
        if event.get("peerDirected") is True:
            return False
        text = str(event.get("text", "")).lstrip().upper()
        if (event.get("level") in {"urgent", "blocking"} or event.get("blocking") is True
                or text.startswith(("URGENT:", "BLOCKING:"))):
            return True
    return include_info and (kind in URGENT_KINDS or kind in {"message", "slow", "stalled"}
                             or event.get("level") == "urgent")


def read_owner(owner):
    try:
        data = json.loads((owner / "ack.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"version": 1, "jobs": {}}
    if (not isinstance(data, dict) or type(data.get("version")) is not int or data.get("version") != 1
            or not isinstance(data.get("jobs"), dict)
            or any(not isinstance(c, dict) or set(c) != {"log", "through", "seen", "completed"}
                   or not isinstance(c["log"], str)
                   or any(type(c[k]) is not int or c[k] < 0 for k in ("through", "seen", "completed"))
                   for c in data["jobs"].values())):
        raise ValueError("invalid owner ack.json")
    return data


def cursor_for(job, data):
    try:
        stat = (job / "live.jsonl").stat()
        identity, size = f"{stat.st_dev}:{stat.st_ino}", stat.st_size
    except FileNotFoundError:
        identity, size = "", 0
    cursor = data["jobs"].get(job.name)
    if (cursor is None or cursor["log"] != identity
            or max(cursor[k] for k in ("through", "seen", "completed")) > size):
        cursor = {"log": identity, "through": 0, "seen": 0, "completed": 0}
    return cursor


@contextmanager
def edit_cursor(job):
    with (job.parent / "ack.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = read_owner(job.parent)
        cursor = cursor_for(job, data)
        yield cursor
        data["jobs"][job.name] = cursor
        save(job.parent / "ack.json", data)


def event_lines(job, offset=0):
    """Yield complete JSON objects and their byte boundaries; retain partial lines."""
    try:
        with (job / "live.jsonl").open("rb") as stream:
            stream.seek(offset)
            while raw := stream.readline():
                if not raw.endswith(b"\n"):
                    break
                end = stream.tell()
                try:
                    event = json.loads(raw)
                except (ValueError, UnicodeDecodeError):
                    continue
                if isinstance(event, dict) and isinstance(event.get("kind"), str):
                    yield end, event
    except FileNotFoundError:
        return


def pending(job, include_info=False):
    cursor = cursor_for(job, read_owner(job.parent))
    events, inputs = [], set()
    for end, event in event_lines(job, cursor["through"]):
        identifier = event.get("inputId")
        if event["kind"] in RUNNER_BOUNDARIES:
            inputs.clear()
        elif isinstance(identifier, str):
            if event["kind"] == "question":
                inputs.add(identifier)
            elif event["kind"] == "question_answered":
                inputs.discard(identifier)
        if urgent(event, include_info):
            events.append((end, event))
    return [(end, event) for end, event in events
            if not (event["kind"] == "question" and isinstance(event.get("inputId"), str)
                    and event["inputId"] not in inputs)
            and not (event.get("kind") == "turn_completed" and end <= cursor["completed"])]


def displayed(job, end):
    with edit_cursor(job) as cursor:
        cursor["seen"] = max(cursor["seen"], end)


def acknowledge(job, completion=None):
    with edit_cursor(job) as cursor:
        if completion is None:
            cursor["through"] = max(cursor["through"], cursor["seen"])
        else:
            cursor["completed"] = max(cursor["completed"], completion)
