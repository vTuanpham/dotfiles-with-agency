"""Direct native session messages, independent of Bridge job ownership."""

import json
import os
import uuid
from pathlib import Path, PureWindowsPath

from agent_session.peer import address, envelope
from codex_wake.client import MAX_MESSAGE, Wake, connection

from . import owner_binding
from .core import WORKER_FLAG


def identity():
    current = owner_binding.identity()
    if current is None:
        raise ValueError("Native sender identity unavailable; run inside the originating agent session")
    return current["backend"] + ":" + current["session_id"]


def session_cwd(value):
    if (isinstance(value, str) and 0 < len(value) <= 4096
            and not any(ord(char) < 32 or ord(char) == 127 for char in value)
            and (value.startswith("/") or PureWindowsPath(value).is_absolute())):
        return value
    return None


def native_result(result):
    content = result.get("content")
    error = result.get("isError")
    if (
        error is not None
        and type(error) is not bool
        or error is True
        or not isinstance(content, list)
        or len(content) != 1
        or not isinstance(content[0], dict)
        or content[0].get("type") != "text"
        or not isinstance(content[0].get("text"), str)
    ):
        raise RuntimeError("Native session query rejected")
    try:
        data = json.loads(content[0]["text"])
    except ValueError:
        raise RuntimeError("Invalid native session query response") from None
    if not isinstance(data, dict):
        raise RuntimeError("Invalid native session query response")
    return data


def loaded_codex_sessions():
    """Read live local roots without borrowing a Codex task identity."""
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser()
    rows = []
    unavailable = []
    with connection(home) as call:
        page = call("thread/loaded/list", {"limit": 50})
        identifiers, cursor = page.get("data"), page.get("nextCursor")
        if not isinstance(identifiers, list) or (cursor is not None and not isinstance(cursor, str)):
            raise RuntimeError("Invalid Codex loaded-thread inventory")
        for identifier in identifiers[:50]:
            target = "codex:" + identifier if isinstance(identifier, str) else ""
            address(target)
            try:
                row = call("thread/read", {"threadId": identifier, "includeTurns": False}).get("thread")
            except RuntimeError:
                unavailable.append("codex loaded-thread metadata unavailable")
                break
            if (not isinstance(row, dict) or row.get("id") != identifier
                    or "parentThreadId" not in row or "sessionId" not in row):
                raise RuntimeError("Invalid Codex loaded-thread metadata")
            if row["parentThreadId"] is not None or row["sessionId"] != identifier:
                continue
            status, title = row.get("status"), row.get("name")
            if (not isinstance(status, dict) or not isinstance(status.get("type"), str)
                    or (title is not None and not isinstance(title, str))):
                raise RuntimeError("Invalid Codex loaded-thread metadata")
            if status["type"] in ("active", "idle"):
                entry = {"address": target, "title": title, "status": status["type"],
                         "cwd": session_cwd(row.get("cwd"))}
                # A fresh local tab can already have a rollout path but no file.
                rollout = row.get("path")
                if status["type"] == "idle" and (not rollout or (
                    isinstance(rollout, str) and rollout.startswith("/") and not Path(rollout).is_file()
                )):
                    entry.update(status="unavailable", reason="No saved history. Start a first turn.")
                rows.append(entry)
    return {"version": 1, "sessions": rows, "truncated": cursor is not None or len(identifiers) > 50,
            "unavailable_sources": unavailable}


def codex_sessions():
    """Bounded native discovery; keep the server's truncation/unavailability flags."""
    harness, session = address(identity())
    if harness != "codex":
        return loaded_codex_sessions()
    context = Wake(session)
    with connection(context.home) as call:
        data = native_result(
            call(
                "mcpServer/tool/call",
                {
                    "threadId": context.thread,
                    "server": "codex_tui",
                    "tool": "list_threads",
                    "arguments": {"limit": 50},
                },
            )
        )
        if (
            data.get("schemaVersion") not in (4, 5)
            or not isinstance(data.get("threads"), list)
            or not isinstance(data.get("pinnedThreads"), list)
            or not isinstance(data.get("unavailableHosts"), list)
            or not isinstance(data.get("unavailableSources"), list)
        ):
            raise RuntimeError("Unsupported native task inventory")
        truncated = data.get("truncated", len(data["threads"]) >= 50 if data["schemaVersion"] == 5 else None)
        if type(truncated) is not bool:
            raise RuntimeError("Invalid native task inventory completion state")
        rows = []
        missing = {}
        for row in [*data["pinnedThreads"], *data["threads"]]:
            if not isinstance(row, dict) or row.get("kind") != "codex":
                continue
            target = "codex:" + row["id"] if isinstance(row.get("id"), str) else ""
            address(target)
            entry = {"address": target, "title": row.get("title"), "status": row.get("status"),
                     "cwd": session_cwd(row.get("cwd"))}
            if entry["cwd"] is None:
                missing.setdefault(row["id"], []).append(entry)
            rows.append(entry)
        if missing:
            # The task inventory can omit directories on a full page.
            try:
                page = call("thread/list", {"limit": 100}).get("data")
            except (OSError, ValueError, RuntimeError):
                page = None
            if isinstance(page, list):
                for row in page:
                    if isinstance(row, dict) and isinstance(row.get("id"), str):
                        for entry in missing.get(row["id"], ()):
                            entry["cwd"] = session_cwd(row.get("cwd"))
    return {
        "version": 1,
        "sessions": rows,
        "truncated": truncated,
        "unavailable_hosts": data.get("unavailableHosts"),
        "unavailable_sources": data.get("unavailableSources"),
    }


def sessions():
    from . import agy_messages, claude_messages, inbox_messages, opencode_messages

    address(identity())
    try:
        data = codex_sessions()
    except (OSError, ValueError, RuntimeError):
        data = {"version": 1, "sessions": [], "truncated": False,
                "unavailable_sources": ["codex native inventory unavailable"]}
    inbox_addresses = set()
    for name, provider in (
        ("claude", claude_messages),
        ("agy Inbox", inbox_messages),
        ("agy", agy_messages),
        ("opencode", opencode_messages),
    ):
        try:
            rows = provider.sessions()
            if provider is inbox_messages:
                inbox_addresses.update(row["address"] for row in rows)
            elif provider is agy_messages:
                rows = [row for row in rows if row["address"] not in inbox_addresses]
            data["sessions"].extend(rows)
        except (OSError, ValueError, RuntimeError):
            data.setdefault("unavailable_sources", []).append(f"{name} native inventory unavailable")
    return data


def send(target, text):
    """One attempt, native transport only. Acceptance never means read or approval."""
    if os.environ.get(WORKER_FLAG):
        raise RuntimeError(
            "delegated workers must use job messages: TO <peer>: for siblings, "
            "URGENT: for a root blocker; native message send is root-to-root only"
        )
    harness, recipient = address(target)
    sender = identity()
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Message must be nonempty text")
    body_bytes = len(text.encode("utf-8"))
    if harness != "codex" and body_bytes > 16384:
        raise ValueError("Message exceeds 16384 UTF-8 bytes")
    identifier = str(uuid.uuid4())
    packet = {"version": 1, "id": identifier, "sender": sender, "recipient": target, "text": text}
    if sender.startswith("agy:"):
        from .agy_messages import refresh_registration

        refresh_registration(sender)
    if harness == "claude":
        from .claude_messages import send

        return send(packet)
    if harness == "opencode":
        from .opencode_messages import send

        return send(packet)
    if harness == "agy":
        from .agy_messages import send

        return send(packet)
    if harness != "codex":
        raise RuntimeError(f"Native agent messaging is unavailable for {harness}; no chat fallback")
    # A foreign sender uses the recipient's task context as a clearly labelled Bridge relay.
    source_harness, source_session = address(sender)
    header = envelope({**packet, "text": ""})
    if source_harness != "codex":
        header = "Forwarded by Bridge through this recipient's Codex task context.\n" + header
    body_limit = MAX_MESSAGE - len(header.encode("utf-8"))
    if body_bytes > body_limit:
        raise RuntimeError(
            f"Codex message body is {body_bytes} UTF-8 bytes. Maximum is {body_limit} bytes after the "
            f"Bridge header ({MAX_MESSAGE}-byte native limit)."
        )
    context = Wake(source_session if source_harness == "codex" else recipient)
    context.check()
    context.send(header + text, recipient=recipient)
    return {
        "version": 1,
        "id": identifier,
        "sender": sender,
        "recipient": target,
        "status": "accepted",
        "transport": "codex-task-mcp",
    }
