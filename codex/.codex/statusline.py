# SPDX-License-Identifier: Apache-2.0
"""Orbit, adapted from the OpenAI Codex create-statusline Python starter."""

import json
import re
import subprocess
import sys
import time
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from functools import partial
from itertools import groupby
from pathlib import PurePath
from typing import NamedTuple

URI = "ui://orbit-statusline/footer"
# Provider colors carry through to their running workers.
TEAL, PINK, MAUVE, PEACH = "#94e2d5", "#f5c2e7", "#cba6f7", "#fab387"
LAVENDER, SKY, GREEN = "#b4befe", "#89dceb", "#a6e3a1"
AMBER, MAROON, ROSE = "#f9e2af", "#eba0ac", "#f38ba8"
TRACK, DIM = "#757f96", "#a1abc1"
FOLDER, BRANCH, BOLT = chr(0xF07C), chr(0xE0A0), chr(0xF0E7)
TOOL = {
    "name": "statusline",
    "title": "Orbit",
    "description": "Show model, workspace, context and allowance in the Codex footer.",
    "inputSchema": {"type": "object", "properties": {}},
    "_meta": {
        "openai/ui": {"entrypoints": [{"type": "statusline", "resourceUri": URI}]}
    },
}

# Codex's turn indicator already names the activity.
ORBIT = {
    "starting": ("◌", DIM),
    "ready": ("○", DIM),
    "working": ("◜◝◞◟", TEAL),
    "waiting": ("◇", AMBER),
    "thinking": ("◐◓◑◒", LAVENDER),
}

CREW_STATES = {
    "input": ("?", AMBER),
    "stalled": ("!", ROSE),
    "retrying": ("↻", MAROON),
    "waiting": ("⌁", SKY),
    "ready": ("✓", GREEN),
    "idle": ("○", DIM),
    "running": ("●", TEAL),
}
URGENT = ("input", "stalled")
HARNESSES = {"codex": ("◈", TEAL), "claude": ("✳", PEACH),
             "agy": ("✦", MAUVE), "opencode": ("◫", SKY), "native": ("◉", TEAL)}
ACCOUNT_HARNESSES = {"codex": "Codex", "claude": "Claude", "agy": "Agy", "opencode": "OpenCode"}
WINDOWS = {300: "h", 10080: "w", 43200: "m"}
PET_COLUMNS = 12
EFFORT_COLORS = (TEAL, GREEN, AMBER, PEACH, MAROON, PINK, MAUVE)
SPARK = "▁▂▃▄▅▆▇█"
NODE_LIMIT = 256
EXECUTOR = ThreadPoolExecutor(max_workers=3)


class Worker(NamedTuple):
    state: str
    backend: str
    name: str | None
    model: str | None = None
    effort: str | None = None
    created: int | None = None


def load_efforts(_selection):
    try:
        result = subprocess.run(
            ["model-guide", "models", "--backend", "codex", "--json"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=4, check=True,
        )
        return {model["id"]: levels for model in json.loads(result.stdout)["models"]
                if isinstance(levels := model.get("efforts"), list)
                and all(isinstance(level, str) and level for level in levels)
                and len(set(levels)) == len(levels)}
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def crew_workers(thread_id):
    """Read Bridge's assessment for this root, retaining only display states."""
    try:
        result = subprocess.run(
            ["agent-bridge", "status", "--json", "--no-quotas", "--root", f"codex:{thread_id}"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=4, check=True,
        )
        snapshot = json.loads(result.stdout)
        if snapshot["schema_version"] != 1:
            return ()
        owners = {owner["id"] for owner in snapshot["owners"]
                  if (owner["root_backend"], owner["root_session_id"]) == ("codex", thread_id)}
        workers = []
        for job in snapshot["jobs"]:
            if job["owner"] not in owners or job["retired_at"] is not None:
                continue
            state = job["state"]
            if state in {"blocked_on_question", "waiting_for_root"}:
                state = "input"
            elif job["stall"]["state"] == "stalled":
                state = "stalled"
            elif state == "idle" and job["awaiting_root"]:
                state = "ready"
            elif state in ("waiting_for_heavy", "paused") or job.get("waiting"):
                state = "waiting"
            if state in CREW_STATES:
                workers.append(Worker(state, job.get("backend"), job.get("name")))
        return tuple(workers)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return ()


def native_workers(thread_id):
    try:
        result = subprocess.run(
            ["codex-wake", "crew", "--names", "--thread", thread_id],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=4, check=True,
        )
        states = json.loads(result.stdout)
        if not isinstance(states, list):
            return ()
        workers = []
        for row in states:
            if not isinstance(row, dict) or row.get("state") not in CREW_STATES:
                continue
            name = row.get("task") or row.get("name") or row.get("agentRole")
            model, effort, created = row.get("model"), row.get("reasoningEffort"), row.get("createdAt")
            if all(value is None or isinstance(value, str) for value in (name, model, effort)):
                workers.append(Worker(row["state"], "native", name, model, effort,
                                      created if type(created) is int and created > 0 else None))
        return tuple(workers)
    except (OSError, subprocess.SubprocessError, ValueError, TypeError):
        pass
    return ()


def git_status(cwd):
    """Read tracked changes without refreshing the index or contacting a remote."""
    try:
        result = subprocess.run(
            ["git", "--no-optional-locks", "status", "--porcelain=v2", "--branch", "--untracked-files=no"],
            cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=1, check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return ()
    headers = {}
    dirty = 0
    for line in result.stdout.splitlines():
        if line.startswith(b"# branch."):
            key, _, value = line[9:].partition(b" ")
            headers[key] = value.decode(errors="replace")
        elif line.startswith((b"1 ", b"2 ", b"u ")):
            dirty += 1
    branch = headers.get(b"head")
    if not branch:
        return ()
    if branch == "(detached)":
        branch = headers.get(b"oid", branch)[:8]
    parts = [span(f"{BRANCH} {label(branch, 18)}", GREEN)]
    if ab := re.fullmatch(r"\+(\d+) -(\d+)", headers.get(b"ab", "")):
        for mark, count in zip("↑↓", ab.groups()):
            if count != "0":
                parts.append(span(f" {mark}{count}", SKY))
    if dirty:
        parts.append(span(f" ●{dirty}", AMBER))
    return (item(*parts),)


def account_quotas(cwd, *, refresh=False):
    args = ["refresh", "--backend", "all", "--if-stale"] if refresh else ["snapshot"]
    try:
        result = subprocess.run(
            ["agent-accounts", *args], cwd=cwd, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=240 if refresh else 5, check=True,
        )
        snapshot = json.loads(result.stdout)
        if snapshot["schema_version"] == 1:
            return tuple(account for account in snapshot["quotas"]
                         if isinstance(account, dict) and account.get("backend") in ACCOUNT_HARNESSES
                         and isinstance(account.get("account"), str) and type(account.get("active")) is bool
                         and account.get("freshness") in ("fresh", "stale", "unknown")
                         and all(account.get(key) is None or isinstance(account[key], str)
                                 for key in ("status", "last_refresh_status", "refresh_status"))
                         and isinstance(account.get("windows"), list)
                         and all(isinstance(window, dict) and isinstance(window.get("label"), str)
                                 and all(window.get(key) is None or isinstance(window[key], str)
                                         for key in ("pool_id", "source_window"))
                                 and (window.get("window_minutes") is None
                                      or type(window["window_minutes"]) is int)
                                 for window in account["windows"]))
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        pass
    return ()


class Probe:
    """The footer refresh never waits for a host command."""

    def __init__(self, read, active_seconds):
        self.probe = read
        self.active_seconds = active_seconds
        self.pending = None
        self.requested = self.key = None
        self.result = ()
        self.observed = 0

    def read(self, key, *, busy=False):
        if not isinstance(key, str) or not key:
            return ()
        now = time.monotonic()
        if self.pending is not None and self.pending.done():
            self.key, self.result = self.requested, self.pending.result()
            self.observed = now
            self.pending = None
        interval = self.active_seconds if busy or self.result else 60
        if self.pending is None and (key != self.key or now - self.observed >= interval):
            self.requested = key
            self.pending = EXECUTOR.submit(self.probe, key)
        return self.result if key == self.key else ()


CREW = Probe(crew_workers, 10)
EFFORT_INVENTORY = Probe(load_efforts, 300)
NATIVE = Probe(native_workers, 5)
ACCOUNTS = Probe(account_quotas, 60)
REFRESH = Probe(partial(account_quotas, refresh=True), 300)
GIT = Probe(git_status, 5)
CONTEXT_HISTORY = deque(maxlen=8)
CONTEXT_THREAD = None


def label(value, limit):
    printable = "".join(char for char in value if char.isprintable()).strip()
    return printable if len(printable) <= limit else printable[:limit - 1] + "…"


def span(value, color, *, bold=False):
    return {
        "type": "text",
        "props": {"color": color, "weight": "bold" if bold else "normal"},
        "children": [value],
    }


def item(*children):
    """One footer field. The row wraps between fields, never inside one."""
    return {"type": "text", "props": {"preserveWhitespace": True}, "children": list(children)}


def section(*children):
    # Keep the divider with its heading when the terminal wraps.
    return item(span("┊ ", TRACK), *children)


def joined(parts, gap):
    return [node for index, part in enumerate(parts) for node in ([gap] if index else []) + part]


def plain(node):
    if isinstance(node, str):
        return node
    if node["type"] == "spacer":
        return ""
    if node["type"] in ("row", "col"):
        gap = "\n" if node["type"] == "col" else " " * node["props"]["gap"]
        return gap.join(filter(None, map(plain, node["children"])))
    return "".join(map(plain, node["children"]))


def nodes(node):
    return 1 if isinstance(node, str) else 1 + sum(map(nodes, node.get("children", ())))


def remaining_percent(used):
    if type(used) not in (int, float) or not 0 <= used < float("inf"):
        return None
    return round(max(0, 100 - used))


def countdown(reset, now):
    if type(reset) is int and reset > now:
        hours, minutes = divmod((reset - now + 59) // 60, 60)
        days, hours_in_day = divmod(hours, 24)
        return f"{days}d{hours_in_day}h" if days else f"{hours}h{minutes:02}m" if hours else f"{minutes}m"
    return ""


def gauge(name, remaining, color, *, reset=""):
    """Four slanted cells, rounded to the nearest quarter as in Wake."""
    parts = [span(name + " ", DIM)]
    if type(remaining) is not int or not 0 <= remaining <= 100:
        return parts + [span("?", DIM)]
    ink = ROSE if remaining <= 10 else AMBER if remaining <= 25 else color
    full = (remaining + 12) // 25
    parts.extend([span(f"{remaining}%", ink, bold=True), " "])
    if full:
        parts.append(span("▰" * full, ink))
    if full < 4:
        parts.append(span("▱" * (4 - full), TRACK if full else ink))
    if reset:
        parts.append(span(f" ↻{reset}", DIM))
    return parts


def cached_window_labels(window):
    duration = WINDOWS.get(window.get("window_minutes"))
    pool = window.get("pool_id")
    source = window.get("source_window")
    raw = source if pool and source else window["label"]
    period = duration or {"5h": "h", "7d": "w", "weekly": "w", "30d": "m"}.get(raw, raw)
    if pool and source:
        pool = pool.removesuffix("-" + source.replace("_", "-"))
        return label("G" if pool == "gemini" else pool, 12), label(period, 15)
    return "", label(period, 15)


def cached_reset(window, now):
    """Show a countdown for depleted pools with an unambiguous reset time."""
    remaining, reset = window.get("remaining_percent"), window.get("resets")
    if type(remaining) is not int or remaining > 10 or not isinstance(reset, str):
        return ""
    try:
        at = datetime.fromisoformat(reset.replace("Z", "+00:00"))
        return countdown(int(at.timestamp()), now) if at.tzinfo else ""
    except (ValueError, OverflowError, OSError):
        return ""


def quota_readings(cwd):
    # A slow provider must not delay the local cache or hide a newer reading from Wake.
    cached = ACCOUNTS.read(cwd)
    refreshed = REFRESH.read(cwd, busy=True)
    if refreshed and (ACCOUNTS.key != cwd or REFRESH.observed > ACCOUNTS.observed):
        return refreshed
    return cached


def account_issue(row):
    if any(window.get("remaining_percent") is not None for window in row["windows"]):
        return None
    status = row.get("status")
    refresh = row.get("last_refresh_status") or row.get("refresh_status")
    if row["backend"] == "opencode" and status == "no Console workspace":
        return "∅" if row["freshness"] == "fresh" else "~∅", DIM
    if row["backend"] == "claude" and status == "cswap stale":
        return "↻ cswap add", AMBER
    if status in ("relogin required", "token expired", "no credentials") or refresh in ("missing_auth", "unauthorized"):
        return f"{chr(0xF023)} sign in", AMBER
    if refresh not in (None, "not_requested", "ok"):
        return "!", MAROON
    return None


def account_batches(rows):
    """Share a single sign-in or error mark across adjacent affected accounts."""
    for issue, batch in groupby(rows, key=account_issue):
        if issue:
            yield issue, list(batch)
        else:
            for row in batch:
                yield None, [row]


def cached_quotas(accounts, now):
    """Wrap between accounts and window pairs, keeping each provider together."""
    fields = []
    for backend, title in ACCOUNT_HARNESSES.items():
        rows = sorted((row for row in accounts if row["backend"] == backend), key=lambda row: not row["active"])
        if not rows:
            continue
        groups = []
        mark, color = HARNESSES[backend]
        for issue, batch in account_batches(rows):
            head = [span(f"{mark} {title}", color, bold=True)] if not groups else [span("·", TRACK)]
            if backend != "opencode" or len(rows) > 1:
                for row in batch:
                    alias = label(row["account"], 8)
                    head.append(span(f" {alias}", color if row["active"] else DIM, bold=row["active"]))
            if issue:
                groups.append(item(*head, " ", span(*issue)))
                continue
            row, = batch
            if row["windows"] and row["freshness"] != "fresh":
                head.append(span("~", DIM))
            if row.get("last_refresh_status") not in (None, "ok", "not_requested"):
                head.append(span("!", MAROON))
            windows = row["windows"]
            if not windows:
                groups.append(item(*head, " ", span("?", DIM)))
            for start in range(0, len(windows), 2):
                parts = [*head, " "] if start == 0 else []
                last_pool = ""
                for offset, window in enumerate(windows[start:start + 2]):
                    pool, period = cached_window_labels(window)
                    if offset:
                        parts.append("  " if pool != last_pool else " ")
                    if pool and pool != last_pool:
                        parts.append(span(f"{pool}·", color))
                    parts.extend(gauge(period, window.get("remaining_percent"), color,
                                       reset=cached_reset(window, now)))
                    last_pool = pool
                groups.append(item(*parts))
        groups[0] = section(*groups[0]["children"])
        fields.extend(groups)
    return fields


def effort_indicator(model_id, effort):
    if not effort:
        return None
    if model_id:
        levels = (EFFORT_INVENTORY.result or {}).get(model_id, ())
        if effort in levels:
            filled = levels.index(effort) + 1
            lit = [span("●", color) for color in EFFORT_COLORS[:filled]]
            if filled > len(lit):
                lit.append(span("●" * (filled - len(lit)), EFFORT_COLORS[-1]))
            rest = len(levels) - filled
            return lit + [span("○" * rest, TRACK)] if rest else lit
    return [span(label(effort, 12), DIM)]


def crew_fields(workers, now):
    counts = Counter(worker.state for worker in workers)
    visible = [worker for state in URGENT for worker in workers if worker.state == state][:2]
    running = [worker for worker in workers if worker.state == "running"]
    slots = 2 - len(visible)
    if slots and len(running) > slots:
        offset = (now // 10 * slots) % len(running)
        running = running[offset:] + running[:offset]
    visible.extend(running[:slots])
    counts.subtract(worker.state for worker in visible)
    summary = [span("Crew", DIM)]
    for state, (mark, color) in CREW_STATES.items():
        if counts[state]:
            summary.append(span(f" {mark}{counts[state]}", color))
    fields = [section(*summary)]
    for index, worker in enumerate(visible):
        mark, color = HARNESSES.get(worker.backend, CREW_STATES["running"])
        parts = [span(mark, color)]
        if isinstance(worker.name, str) and (short := label(worker.name, 18)):
            parts.append(span(" " + short.replace("_", " "), "primary", bold=True))
        if worker.state in URGENT:
            symbol, ink = CREW_STATES[worker.state]
            parts.append(span(f" {symbol} {worker.state}", ink, bold=True))
        if worker.model:
            name = worker.model.removeprefix("gpt-").replace("-", " ").title()
            parts.append(span(" " + label(name, 14), LAVENDER))
        if effort := effort_indicator(worker.model, worker.effort):
            parts.extend([" ", *effort])
        if worker.created is not None and worker.created <= now:
            minutes, seconds = divmod(now - worker.created, 60)
            hours, minutes = divmod(minutes, 60)
            age = f"{hours}h{minutes:02}m" if hours else f"{minutes}m" if minutes else f"{seconds}s"
            parts.append(span(" " + age, DIM))
        fields.append(section(*parts) if index else item(*parts))
    return fields


def context_trend(thread_id, remaining, minute):
    global CONTEXT_THREAD
    if not thread_id or thread_id != CONTEXT_THREAD:
        CONTEXT_HISTORY.clear()
        CONTEXT_THREAD = thread_id
    if not thread_id or remaining is None:
        return ""
    if CONTEXT_HISTORY and CONTEXT_HISTORY[-1][0] == minute:
        CONTEXT_HISTORY[-1] = (minute, remaining)
    else:
        CONTEXT_HISTORY.append((minute, remaining))
    values = [value for _, value in CONTEXT_HISTORY]
    low, high = min(values), max(values)
    return "".join(SPARK[round((value - low) * 7 / (high - low))] for value in values) if high > low else ""


def render(state):
    """Return the UI tree for this resource read's thread."""
    thread = state.get("thread", {})
    model = thread.get("model", {})
    agent = thread.get("agent", {}).get("state")
    cwd = thread.get("workspace", {}).get("cwd")
    now = int(time.time())
    context = (thread.get("usage") or {}).get("context") or {}
    thread_id = thread.get("id")
    busy = agent in {"working", "thinking", "waiting"}
    workers = NATIVE.read(thread_id, busy=busy) + CREW.read(thread_id, busy=busy)
    # One catalog covers every model. Refresh once when the selection changes.
    selections = {(w.model, w.effort) for w in workers if w.model and w.effort and w.state != "idle"}
    if isinstance(model.get("id"), str) and isinstance(model.get("reasoning_level"), str):
        selections.add((model["id"], model["reasoning_level"]))
    if selections:
        EFFORT_INVENTORY.read(json.dumps(sorted(selections)))

    # Keep active workers visible even when the terminal only fits a few fields.
    frames, ink = ORBIT.get(agent, ORBIT["ready"])
    model_name = label(model.get("display_name") or "Codex", 30) or "Codex"
    model_name = re.sub(r"^GPT-(\d+(?:\.\d+)?)[ -]*", r"\1 ", model_name).rstrip()
    session = [span(frames[now % len(frames)], ink, bold=True), " ", span(model_name, LAVENDER, bold=True)]
    if effort := effort_indicator(model.get("id"), model.get("reasoning_level")):
        session += [" ", *effort]
    if model.get("service_tier") in ("fast", "priority"):
        session.append(span(f" {BOLT}", AMBER))
    fields = [item(*session)]
    if workers:
        fields.extend(crew_fields(workers, now))

    if cwd:
        directory = PurePath(cwd)
        if name := label(directory.name or directory.anchor, 22):
            fields.append(section(span(FOLDER, SKY), " ", span(name, "primary")))
        fields.extend(GIT.read(cwd, busy=busy))

    remaining = remaining_percent(context.get("used_percentage"))
    trend = context_trend(thread_id, remaining, now // 60)
    if remaining is not None:
        color = ROSE if remaining <= 10 else AMBER if remaining <= 25 else SKY
        meter = [span("Ctx ", DIM), span(f"{remaining}%", color, bold=True)]
        size = context.get("context_window_size")
        if type(size) is int and size > 0:
            meter.append(span(f"/{size / 1000:.0f}k" if size >= 1000 else f"/{size}", DIM))
        if trend:
            meter.append(span(" " + trend, SKY))
        fields.append(section(*meter))
    cost = ((thread.get("usage") or {}).get("cost") or {}).get("total_cost_usd")
    if type(cost) in (float, int) and 0 < cost < float("inf"):
        fields.append(item(span(f"${cost:.2f}", GREEN)))
    limits = (state.get("account") or {}).get("rate_limits") or []
    codex_limit = next((limit for limit in limits if limit.get("limit_id") == "codex"), {})
    windows = []
    for key in ("primary_limit", "secondary_limit"):
        window = codex_limit.get(key) or {}
        name = WINDOWS.get(window.get("window_minutes"))
        remaining = remaining_percent(window.get("used_percent"))
        if name and remaining is not None:
            windows.append(gauge(name, remaining, TEAL, reset=countdown(window.get("resets_at"), now)))
    if windows:
        fields.append(section(span(HARNESSES["codex"][0], TEAL), " ", *joined(windows, "  ")))
    props = {"gap": 1, "rowGap": 0, "wrap": "wrap"}
    tree = {"type": "row", "props": props, "children": fields}
    budget = NODE_LIMIT - nodes(tree) - 2  # Outer row and spacer.
    for group in cached_quotas(quota_readings(cwd), now):
        budget -= nodes(group)
        if budget < 0:
            break
        fields.append(group)
    version = (state.get("app") or {}).get("cli_version", "").split("-", 1)[0].split(".")
    if (len(version) != 3 or not all(part.isascii() and part.isdecimal() for part in version)
            or tuple(map(int, version)) < (0, 175, 0)):
        return plain(tree)
    # The pet overlays the last cells of every footer row. Reserve that edge before wrapping.
    return {"type": "row", "props": {"gap": PET_COLUMNS, "wrap": "nowrap"},
            "children": [tree, {"type": "spacer"}]}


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
