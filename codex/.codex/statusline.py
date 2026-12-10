# SPDX-License-Identifier: Apache-2.0
"""Orbit, adapted from the OpenAI Codex create-statusline Python starter."""

import json
import re
import subprocess
import sys
import time
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import PurePath

URI = "ui://orbit-statusline/footer"
# Harness inks match Wake: Codex teal, Claude pink, agy mauve, OpenCode warm paper.
TEAL, PINK, MAUVE, PEACH = "#94e2d5", "#f5c2e7", "#cba6f7", "#fab387"
LAVENDER, SKY, GREEN = "#b4befe", "#89dceb", "#a6e3a1"
AMBER, MAROON, ROSE = "#f9e2af", "#eba0ac", "#f38ba8"
TRACK, DIM = "#585b70", "status-metadata"
TOOL = {
    "name": "statusline",
    "title": "Orbit",
    "description": "Show model, workspace, context and allowance in the Codex footer.",
    "inputSchema": {"type": "object", "properties": {}},
    "_meta": {
        "openai/ui": {"entrypoints": [{"type": "statusline", "resourceUri": URI}]}
    },
}

# The orbit mark: Codex's own turn indicator already names the activity, so only the mark moves.
ORBIT = {
    "starting": ("◌", DIM),
    "ready": ("○", DIM),
    "working": ("◜◝◞◟", TEAL),
    "waiting": ("◇", AMBER),
    "thinking": ("◐◓◑◒", LAVENDER),
}

CREW_STATES = {
    "input": ("?", "warning"),
    "stalled": ("!", "danger"),
    "retrying": ("↻", MAROON),
    "waiting": ("⌁", SKY),
    "ready": ("✓", GREEN),
    "idle": ("○", DIM),
    "running": ("●", TEAL),
}
URGENT = ("input", "stalled")
HARNESSES = {"codex": ("◈", TEAL), "claude": ("◆", PINK),
             "agy": ("✦", MAUVE), "opencode": ("○", PEACH), "native": ("◉", TEAL)}
ACCOUNT_HARNESSES = ("claude", "agy", "opencode")
EFFORT = ("minimal", "low", "medium", "high", "xhigh", "max", "ultra")
SPARK = "▁▂▃▄▅▆▇█"
NODE_LIMIT = 256
EXECUTOR = ThreadPoolExecutor(max_workers=2)
EFFORT_INVENTORY = None


def load_efforts():
    try:
        result = subprocess.run(
            ["model-guide", "models", "--backend", "codex", "--json"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=4, check=True,
        )
        return {model["id"]: tuple(level for level in EFFORT if level in model["efforts"])
                for model in json.loads(result.stdout)["models"] if isinstance(model.get("efforts"), list)}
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
                workers.append((state, job.get("backend")))
        return tuple(sorted(workers, key=lambda worker: tuple(CREW_STATES).index(worker[0])))
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return ()


def native_workers(thread_id):
    try:
        result = subprocess.run(
            ["codex-wake", "crew", "--thread", thread_id],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=4, check=True,
        )
        states = json.loads(result.stdout)
        return tuple((state, "native") for state in states if state in CREW_STATES) if isinstance(states, list) else ()
    except (OSError, subprocess.SubprocessError, ValueError, TypeError):
        return ()


def account_quotas(cwd):
    try:
        result = subprocess.run(
            ["agent-accounts", "snapshot"], cwd=cwd,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=4, check=True,
        )
        snapshot = json.loads(result.stdout)
        if snapshot["schema_version"] == 1:
            return tuple(account for account in snapshot["quotas"]
                         if isinstance(account, dict) and account.get("backend") in ACCOUNT_HARNESSES
                         and isinstance(account.get("account"), str) and type(account.get("active")) is bool
                         and account.get("freshness") in ("fresh", "stale", "unknown")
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
NATIVE = Probe(native_workers, 5)
ACCOUNTS = Probe(account_quotas, 60)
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


def joined(parts, gap):
    return [node for index, part in enumerate(parts) for node in ([gap] if index else []) + part]


def plain(node):
    if isinstance(node, str):
        return node
    if node["type"] == "spacer":
        return ""
    if node["type"] in ("row", "col"):
        gap = "\n" if node["type"] == "col" else "   "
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


def gauge(name, remaining, color, *, width=4, reset=""):
    """A hairline that drains as the allowance is spent, then the exact percentage left."""
    head = [span(name, DIM), " "] if name else []
    if type(remaining) is not int or not 0 <= remaining <= 100:
        return head + [span("?", DIM)]
    ink = ROSE if remaining <= 10 else AMBER if remaining <= 25 else color
    full, half = divmod(round(remaining * width * 2 / 100), 2)
    fill = "━" * full + "╸" * half
    line = [span(fill, ink)] if fill else []
    if len(fill) < width:
        line.append(span("─" * (width - len(fill)), TRACK))
    tail = [" ", span(f"↻{reset}", DIM)] if reset else []
    return head + line + [" ", span(f"{remaining}%", ink, bold=True)] + tail


def cached_window_label(window):
    duration = {300: "5h", 10080: "7d", 43200: "30d"}.get(window.get("window_minutes"))
    raw = window["label"]
    pool = window.get("pool_id")
    source = window.get("source_window")
    if pool and source:
        pool = pool.removesuffix("-" + source.replace("_", "-"))
        return label(f"{'G' if pool == 'gemini' else pool}.{duration or source}", 15)
    return duration or label(raw, 15)


def cached_quota_lines(accounts):
    """Each harness's leading window joins the first row; the rest wait for a second one."""
    first, extra = [], []
    for backend in ACCOUNT_HARNESSES:
        rows = sorted((row for row in accounts if row["backend"] == backend), key=lambda row: not row["active"])
        for index, row in enumerate(rows):
            mark, color = HARNESSES[backend]
            head = [span(mark, color)]
            if alias := label(row["account"], 8) if backend != "opencode" or len(rows) > 1 else "":
                head.append(span(alias, "primary" if row["active"] else DIM, bold=row["active"]))
            if row["freshness"] != "fresh":
                head.append(span("~", DIM))
            windows = [gauge(cached_window_label(window), window.get("remaining_percent"), color)
                       for window in row["windows"]] or [[span("?", DIM)]]
            split = 1 if index == 0 else 0
            for target, part in ((first, windows[:split]), (extra, windows[split:])):
                if part:
                    target.append(item(*head, " ", *joined(part, "  ")))
    return first, extra


def effort_indicator(model):
    global EFFORT_INVENTORY
    effort = model.get("reasoning_level")
    if not effort:
        return None
    if model_id := model.get("id"):
        if EFFORT_INVENTORY is None:
            EFFORT_INVENTORY = EXECUTOR.submit(load_efforts)
        if EFFORT_INVENTORY.done():
            levels = EFFORT_INVENTORY.result().get(model_id, ())
            if effort in levels:
                # Filled circles through the selected level; hollow circles for higher levels offered.
                filled = levels.index(effort) + 1
                lit = [span("●" * filled, TEAL)]
                rest = len(levels) - filled
                return lit + [span("○" * rest, TRACK)] if rest else lit
    return [span(label(effort, 12), DIM)]


def crew_fields(workers):
    counts = Counter(state for state, _ in workers)
    parts = []
    running = [HARNESSES.get(backend, CREW_STATES["running"])
               for state, backend in workers if state == "running"]
    if running:
        parts += [span(mark, color) for mark, color in running[:6]]
        if len(running) > 6:
            parts.append(span(f"+{len(running) - 6}", DIM))
    for state, (mark, color) in CREW_STATES.items():
        if state not in URGENT and state != "running" and counts[state]:
            if parts:
                parts.append(" ")
            parts.append(span(f"{mark}{counts[state]}", color))
    badges = [{"type": "badge", "props": {"color": CREW_STATES[state][1]},
               "children": [f"{CREW_STATES[state][0]}{counts[state]}"]}
              for state in URGENT if counts[state]]
    return ([item(*parts)] if parts else []) + badges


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

    # Left: who is working, how hard, and where.
    frames, ink = ORBIT.get(agent, ORBIT["ready"])
    model_name = label(model.get("display_name") or "Codex", 30) or "Codex"
    model_name = re.sub(r"^GPT-(\d+(?:\.\d+)?)-?", r"\1 ", model_name).rstrip()
    session = [span(frames[now % len(frames)], ink, bold=True), " ", span(model_name, TEAL, bold=True)]
    if effort := effort_indicator(model):
        session += [" ", *effort]
    if cwd:
        directory = PurePath(cwd)
        if name := label(directory.name or directory.anchor, 22):
            session += ["  ", span(name, "primary")]
    left = [item(*session)]

    thread_id = thread.get("id")
    busy = agent in {"working", "thinking", "waiting"}
    if workers := NATIVE.read(thread_id, busy=busy) + CREW.read(thread_id, busy=busy):
        left += crew_fields(workers)

    # Right: what is left to spend, this thread's context first.
    right = []
    remaining = remaining_percent(context.get("used_percentage"))
    trend = context_trend(thread_id, remaining, now // 60)
    if remaining is not None:
        right.append(item(*gauge("🧠", remaining, LAVENDER, width=6),
                          *([" ", span(trend, LAVENDER)] if trend else [])))
    limits = (state.get("account") or {}).get("rate_limits") or []
    codex_limit = next((limit for limit in limits if limit.get("limit_id") == "codex"), {})
    windows = []
    for key in ("primary_limit", "secondary_limit"):
        window = codex_limit.get(key) or {}
        name = {300: "5h", 10080: "7d"}.get(window.get("window_minutes"))
        remaining = remaining_percent(window.get("used_percent"))
        if name and remaining is not None:
            windows.append(gauge(name, remaining, TEAL, reset=countdown(window.get("resets_at"), now)))
    if windows:
        right.append(item(span(HARNESSES["codex"][0], TEAL), " ", *joined(windows, "  ")))
    first, extra = cached_quota_lines(ACCOUNTS.read(cwd))
    right += first

    line = {"type": "row", "props": {"gap": 3, "wrap": "wrap"},
            "children": left + right}
    version = (state.get("app") or {}).get("cli_version", "").split("-", 1)[0].split(".")
    if (len(version) != 3 or not all(part.isascii() and part.isdecimal() for part in version)
            or tuple(map(int, version)) < (0, 175, 0)):
        return plain(line)
    if extra:
        details = {"type": "row", "props": {"gap": 3, "wrap": "wrap"}, "children": extra}
        tree = {"type": "col", "props": {"gap": 0}, "children": [line, details]}
        if nodes(tree) <= NODE_LIMIT:
            return tree
    return line if nodes(line) <= NODE_LIMIT else plain(line)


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
