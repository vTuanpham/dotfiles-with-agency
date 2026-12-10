# SPDX-License-Identifier: Apache-2.0
"""Orbit, adapted from the OpenAI Codex create-statusline Python starter."""

import json
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import PurePath

URI = "ui://orbit-statusline/footer"
TOOL = {
    "name": "statusline",
    "title": "Orbit",
    "description": "Show model, workspace, context and allowance in the Codex footer.",
    "inputSchema": {"type": "object", "properties": {}},
    "_meta": {
        "openai/ui": {"entrypoints": [{"type": "statusline", "resourceUri": URI}]}
    },
}

AGENT_STATES = {
    "starting": ("◌", "status-state"),
    "ready": ("○", "status-state"),
    "working": ("✦", "accent"),
    "waiting": ("◇", "yellow"),
    "thinking": ("◐", "magenta"),
}

CREW_STATES = {
    "input": ("?", "yellow"),
    "stalled": ("!", "red"),
    "running": ("●", "accent"),
    "retrying": ("↻", "magenta"),
    "waiting": ("⌁", "status-state"),
    "ready": ("✓", "green"),
}


def crew_counts(thread_id):
    """Read Bridge's assessment for this root, retaining only counts."""
    try:
        result = subprocess.run(
            ["agent-bridge", "status", "--json", "--no-quotas", "--root", f"codex:{thread_id}"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=4, check=True,
        )
        snapshot = json.loads(result.stdout)
        if snapshot["schema_version"] != 1:
            return Counter()
        owners = {owner["id"] for owner in snapshot["owners"]
                  if (owner["root_backend"], owner["root_session_id"]) == ("codex", thread_id)}
        counts = Counter()
        for job in snapshot["jobs"]:
            if job["owner"] not in owners or job["retired_at"] is not None:
                continue
            state = job["state"]
            if state in {"blocked_on_question", "waiting_for_root"}:
                counts["input"] += 1
            elif job["stall"]["state"] == "stalled":
                counts["stalled"] += 1
            elif state == "idle" and job["awaiting_root"]:
                counts["ready"] += 1
            elif state in ("waiting_for_heavy", "paused") or job.get("waiting"):
                counts["waiting"] += 1
            elif state in ("running", "retrying"):
                counts[state] += 1
        return counts
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return Counter()


class CrewPoll:
    """The one-second footer refresh never waits for the Bridge process."""

    def __init__(self):
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.pending = None
        self.requested = self.thread = None
        self.counts = Counter()
        self.observed = 0

    def read(self, thread_id, *, busy):
        if not isinstance(thread_id, str) or not thread_id:
            return Counter()
        now = time.monotonic()
        if self.pending is not None and self.pending.done():
            self.thread, self.counts = self.requested, self.pending.result()
            self.observed = now
            self.pending = None
        interval = 10 if busy or self.counts else 60
        if self.pending is None and (thread_id != self.thread or now - self.observed >= interval):
            self.requested = thread_id
            self.pending = self.executor.submit(crew_counts, thread_id)
        return self.counts if thread_id == self.thread else Counter()


CREW = CrewPoll()


def label(value, limit):
    printable = "".join(char for char in value if char.isprintable()).strip()
    return printable if len(printable) <= limit else printable[:limit - 1] + "…"


def text(value, color, *, bold=False):
    return {
        "type": "text",
        "props": {"color": color, "weight": "bold" if bold else "normal"},
        "children": [value],
    }


def group(*children, gap=" "):
    return {"type": "text", "children": [item for child in children for item in (gap, child)][1:]}


def plain(node):
    if isinstance(node, str):
        return node
    return "".join(map(plain, node["children"]))


def meter(name, used, color):
    if type(used) not in (int, float) or not 0 <= used < float("inf"):
        return None
    remaining = round(max(0, 100 - used))
    color = "red" if remaining <= 10 else "yellow" if remaining <= 25 else color
    filled = (remaining + 12) // 25
    bar = "▰" * filled + "▱" * (4 - filled)
    return text(f"{name}{bar}{remaining}%", color)


def countdown(name, reset):
    now = int(time.time())
    if type(reset) is int and reset > now:
        hours, minutes = divmod((reset - now + 59) // 60, 60)
        days, hours_in_day = divmod(hours, 24)
        duration = f"{days}d{hours_in_day}h" if days else f"{hours}h{minutes:02}m" if hours else f"{minutes}m"
        return text(f"↻{name}·{duration}", "status-metadata")
    return None


def render(state):
    """Return the UI tree for this resource read's thread."""
    thread = state.get("thread", {})
    model = thread.get("model", {})
    agent = thread.get("agent", {}).get("state")
    cwd = thread.get("workspace", {}).get("cwd")
    context = (thread.get("usage") or {}).get("context") or {}
    model_parts = []

    if agent in AGENT_STATES:
        value, color = AGENT_STATES[agent]
        model_parts.append(text(value, color, bold=True))

    model_name = label(model.get("display_name") or "Codex", 30) or "Codex"
    model_parts.append(text(model_name, "status-model", bold=True))
    if effort := label(model.get("reasoning_level") or "", 12):
        model_parts.append(text(effort, "status-metadata"))
    children = [group(*model_parts)]

    counts = CREW.read(thread.get("id"), busy=agent in {"working", "thinking", "waiting"})
    crew = [text(f"{glyph}{counts[name]}", color, bold=True)
            for name, (glyph, color) in CREW_STATES.items() if counts[name]]
    if crew:
        children.append(group(*crew))

    resets = []
    limits = (state.get("account") or {}).get("rate_limits") or []
    codex_limit = next((limit for limit in limits if limit.get("limit_id") == "codex"), {})
    for key in ("primary_limit", "secondary_limit"):
        window = codex_limit.get(key) or {}
        name = {300: "5h", 10080: "7d"}.get(window.get("window_minutes"))
        if name and (quota_meter := meter(name, window.get("used_percent"), "status-limit")):
            children.append(quota_meter)
            if timer := countdown(name, window.get("resets_at")):
                resets.append(timer)

    if context_meter := meter("ctx", context.get("used_percentage"), "status-usage"):
        children.append(context_meter)
    children.extend(resets)

    if cwd:
        directory = PurePath(cwd)
        if name := label(directory.name or directory.anchor, 22):
            children.append(text("⌂\N{NO-BREAK SPACE}" + name, "status-path"))

    line = group(*children, gap="  ")
    version = (state.get("app") or {}).get("cli_version", "").split("-", 1)[0].split(".")
    if (len(version) != 3 or not all(part.isascii() and part.isdecimal() for part in version)
            or tuple(map(int, version)) < (0, 175, 0)):
        return plain(line)
    # Inline text clips the trailing fields instead of squeezing the worker counts.
    line["props"] = {"preserveWhitespace": True}
    return {"type": "text", "props": {"maxLines": 1}, "children": [line]}


def respond(method, params):
    if method == "initialize":
        return {
            "protocolVersion": "2025-06-18",
            "capabilities": {"tools": {}, "resources": {}},
            "serverInfo": {"name": "orbit-statusline", "version": "1.0"},
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": [TOOL]}
    if method == "tools/call":
        if params.get("name") != TOOL["name"]:
            raise ValueError("Unknown tool name")
        return {
            "content": [{"type": "text", "text": f"The statusline resource is {URI}."}]
        }
    if method == "resources/list":
        return {
            "resources": [
                {"name": "footer", "uri": URI, "mimeType": "application/json"}
            ]
        }
    if method == "resources/templates/list":
        return {"resourceTemplates": []}
    if method == "resources/read":
        if params.get("uri") != URI:
            raise ValueError("Unknown resource URI")
        state = params.get("_meta", {}).get("com.openai/codex-statusline-state", {})
        return {
            "contents": [
                {
                    "uri": URI,
                    "mimeType": "application/json",
                    "text": json.dumps(render(state), ensure_ascii=False),
                }
            ]
        }
    raise KeyError(method)


def main():
    for line in sys.stdin.buffer:
        reply = {"jsonrpc": "2.0", "id": None}
        try:
            request = json.loads(line)
            if not isinstance(request, dict) or not isinstance(
                request.get("method"), str
            ):
                reply["error"] = {"code": -32600, "message": "Invalid request"}
            elif "id" not in request:
                continue
            else:
                reply["id"] = request["id"]
                reply["result"] = respond(request["method"], request.get("params", {}))
        except json.JSONDecodeError:
            reply["error"] = {"code": -32700, "message": "Parse error"}
        except KeyError:
            reply["error"] = {"code": -32601, "message": "Method not found"}
        except (TypeError, ValueError, AttributeError):
            reply["error"] = {"code": -32602, "message": "Invalid parameters"}
        print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    main()
