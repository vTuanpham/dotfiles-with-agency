"""Codex app-server transport."""

import json
import os
import re
import select
import shutil
import signal
import subprocess
import time
import tomllib
import uuid
from collections import deque
from pathlib import Path

from . import quota_pressure, worker_input
from .core import (
    MESSAGING_RULE,
    POLL,
    ROOT_SKILLS,
    capped,
    command_env,
    confirm_steer,
    link,
    log,
    log_turn_started,
    poll_steers,
    route_to_peers,
    runner_finished,
    runner_started,
    save,
    worker_env,
)

QUOTA_READ = 120  # seconds between account limit reads while a turn runs
SHARED = ("AGENTS.md", "skills", "plugins", "rules", "hooks.json")


def real_home():
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def home_dir(job):
    return Path(job) / "home" / "codex"


def build_home(job):
    """Private CODEX_HOME: sessions, sqlite and logs live and die with the job; instructions stay shared."""
    real, home = real_home(), home_dir(job)
    home.mkdir(parents=True, exist_ok=True)
    sync_auth(job)  # a runner killed before its finally still hands its refreshed login back
    for path in (home.parent, home):
        path.chmod(0o700)
    for name in (*SHARED, "auth.json"):  # the login is shared too, so a refresh reaches both
        link(real / name, home / name)
    if (real / "config.toml").is_file():  # a fresh copy per turn: codex writes trust decisions into it
        shutil.copy2(real / "config.toml", home / "config.toml")
    return home


def sync_auth(job):
    """If codex replaced the auth.json symlink while refreshing, hand a same-account login back."""
    mine, theirs = home_dir(job) / "auth.json", real_home() / "auth.json"
    if mine.is_symlink() or not mine.is_file():
        return
    try:
        new, old = json.loads(mine.read_text()), json.loads(theirs.read_text())
        same = new["tokens"]["account_id"] == old["tokens"]["account_id"]
        if same and new["last_refresh"] > old["last_refresh"]:
            tmp = theirs.with_name(f".{theirs.name}.{os.getpid()}.tmp")
            tmp.write_text(mine.read_text())
            tmp.chmod(0o600)
            os.replace(tmp, theirs)  # atomic: a crash never leaves a half-written login
            mine.unlink()
            mine.symlink_to(theirs)
            return
    except (OSError, KeyError, ValueError):
        pass
    log(
        job,
        "auth_detached",
        level="urgent",
        message="codex replaced auth.json; the shared login may be stale",
    )


class RpcError(RuntimeError):
    """A server rejection, distinct from an uncertain transport failure."""

    def __init__(self, method, error):
        self.code = error.get("code")
        super().__init__(f"{method}: {error}")


class Rpc:
    def __init__(self, cwd, stderr, state=None):
        self.err = Path(stderr).open("a", encoding="utf-8")
        try:
            job = Path(stderr).parent
            home = build_home(job)
            command = ["codex", "app-server", "--stdio"]
            config = home / "config.toml"
            if config.is_file():
                servers = tomllib.loads(config.read_text(encoding="utf-8")).get("mcp_servers", {})
                for name in ("agent_baton", "orbit-statusline"):
                    if name in servers:
                        command.extend(["-c", f"mcp_servers.{name}.enabled=false"])
            self.p = subprocess.Popen(
                capped(command, state),
                cwd=cwd,
                env=worker_env(job, state=state, CODEX_HOME=str(home)),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=self.err,
                bufsize=0,
                start_new_session=True,
            )
        except Exception:
            self.err.close()
            raise
        self.init_stream()

    def init_stream(self):
        self.buf = bytearray()
        self.events = deque()
        self.seq = 0

    def send(self, m):
        self.p.stdin.write((json.dumps(m, separators=(",", ":")) + "\n").encode())
        self.p.stdin.flush()

    def read(self, timeout=None):
        deadline = None if timeout is None else time.monotonic() + timeout
        complete = b"\n" in self.buf
        while not complete:
            remaining = None if deadline is None else max(0, deadline - time.monotonic())
            r, _, _ = select.select([self.p.stdout], [], [], remaining)
            if not r:
                return None
            data = os.read(self.p.stdout.fileno(), 1 << 20)
            if not data:
                return {"eof": True}
            self.buf.extend(data)
            complete = b"\n" in data
            if deadline is not None and time.monotonic() >= deadline and not complete:
                return None
        line, self.buf = self.buf.split(b"\n", 1)
        return json.loads(line)

    def call(self, method, params=None):
        self.seq += 1
        rid = f"live-{self.seq}"
        self.send({"id": rid, "method": method, "params": params or {}})
        end = time.monotonic() + 300
        while True:
            remaining = end - time.monotonic()
            m = self.read(remaining) if remaining > 0 else None
            if m is None:
                if method in ("thread/resume", "thread/turns/list"):
                    raise TimeoutError(f"timed out: {method}. Check native progress before retrying. "
                                       "If history stays unavailable, start a new job with a short handoff.")
                raise TimeoutError(f"timed out: {method}")
            if m.get("eof"):
                raise RuntimeError(f"Codex app-server disconnected: {method}")
            if m.get("id") == rid and "method" not in m:
                if "error" in m:
                    raise RpcError(method, m["error"])
                return m.get("result") or {}
            self.events.append(m)

    def close(self):
        self.p.stdin.close()
        if self.p.poll() is None:
            try:
                os.killpg(self.p.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        try:
            self.p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(self.p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                self.p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
        self.err.close()


def active_account():
    try:
        out = subprocess.run(["codex-auth", "list", "--skip-api"], env=command_env(),
                             capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""
    row = next((line.split() for line in out.splitlines() if line.lstrip().startswith("*")), [])
    return row[1] if len(row) > 1 else ""


def read_quota(rpc, job, state):
    """The account's current limits, as this worker's app-server sees them; advisory, never fatal."""
    try:
        result = rpc.call("account/rateLimits/read")
    except (RuntimeError, TimeoutError):
        return
    snapshots = list((result.get("rateLimitsByLimitId") or {}).values()) or [result.get("rateLimits")]
    model = state.get("resolvedModel") or state.get("model")
    quota_pressure.feed(job, state, quota_pressure.codex(snapshots, model, time.time()))


def reported_setting(response, key):
    value = response.get(key)
    return (value if isinstance(value, str) and value and value == value.strip() and value.isprintable()
            else None)


def record_settings(state, response):
    state["resolvedModel"] = reported_setting(response, "model")
    state["effectiveEffort"] = reported_setting(response, "reasoningEffort")


def answer_question(rpc, native_id, questions, action, answer):
    if action == "timeout":
        answer = dict.fromkeys(questions, "No reply arrived before the timeout. Proceed using your judgment.")
    rpc.send({"id": native_id, "result": {"answers": {
        key: {"answers": value if isinstance(value, list) else [value]}
        for key, value in (answer or {}).items()
    }}})


def inbox_answer(job, identifier, request):
    keys = request.get("answerKeys", [])
    if not keys or not re.fullmatch(r"[A-Za-z0-9_-]+", str(identifier)):
        return None
    path = Path(job) / "inbox" / f"{identifier}.md"
    if path.is_symlink() or not path.is_file():
        return None
    text = path.read_text(encoding="utf-8").strip()
    lines = (line.partition(":") for line in text.splitlines())
    answer = {keys[0]: text} if len(keys) == 1 else dict(
        (key.strip(), value.strip()) for key, sep, value in lines if sep and key.strip() in keys
    )
    try:
        worker_input.check_answer(request, answer)
    except ValueError:
        return None
    path.unlink(missing_ok=True)
    return "answer", answer


def run(job, state, path, prompt, resume=False, compact=False):
    if state["sandbox"] == "workspace-write":
        (Path(job) / "out").mkdir(exist_ok=True)
    rpc = Rpc(state["cwd"], Path(job) / "codex.stderr.log", state)
    thread = state.get("threadId", "")
    turn = state.get("activeTurnId")
    usage = {}
    quota_read = time.monotonic()
    awaiting = False
    inputs = worker_input.Requests(job)
    known = None
    runner_started(state, path)

    def persist():
        state.update(threadId=thread, activeTurnId=turn)
        save(path, state)

    def send(text, cid=None):
        nonlocal turn
        checkpoint = state.get("inflight")

        def submit(method, args):
            try:
                return rpc.call(method, args)
            except RpcError as exc:
                # Invalid requests were not accepted; transport failures remain uncertain.
                if exc.code == -32600 and cid and (state.get("inflight") or {}).get("id") == cid:
                    state["inflight"] = None
                    persist()
                raise

        base = {
            "threadId": thread,
            "input": [{"type": "text", "text": text}],
            "clientUserMessageId": cid or f"prompt-{uuid.uuid4().hex}",
        }
        if turn:
            for attempt in range(2):
                try:
                    turn = submit("turn/steer", {**base, "expectedTurnId": turn}).get("turnId", turn)
                    persist()
                    return
                except RpcError as exc:
                    if exc.code != -32600:
                        raise
                    if attempt:
                        raise
                    latest = rpc.call("thread/turns/list", {
                        "threadId": thread, "limit": 1, "sortDirection": "desc", "itemsView": "notLoaded",
                    }).get("data", [])
                    active = next((t["id"] for t in latest if t.get("status") == "inProgress"), None)
                    if active == turn:
                        raise
                    turn = active
                    persist()
                    if checkpoint and checkpoint.get("id") == cid:
                        state["inflight"] = checkpoint
                        persist()
                    if not turn:
                        break
        if not turn:
            policy = {"type": "readOnly", "networkAccess": False}
            if state["sandbox"] == "workspace-write":
                policy = {
                    "type": "workspaceWrite",
                    "writableRoots": list(dict.fromkeys([*state["writableRoots"], str(Path(job) / "out")])),
                    "networkAccess": True,
                }
            args = {**base, "sandboxPolicy": policy}
            for k in ("model", "effort"):
                if state.get(k):
                    args[k] = state[k]
            turn = submit("turn/start", args).get("turn", {}).get("id")
            if state.get("model") or state.get("effort"):
                record_settings(state, {})
                try:
                    current = rpc.call("thread/read", {"threadId": thread}).get("thread") or {}
                    record_settings(state, current)
                except (RuntimeError, TimeoutError):
                    pass  # Configuration observation must not undo an accepted turn.
            log_turn_started(job, state, turn)
            if turn:
                log(job, "prompt_accepted", turnId=turn)
        persist()

    try:
        rpc.call(
            "initialize",
            {
                "clientInfo": {"name": "agent-bridge", "version": "1"},
                "capabilities": {"experimentalApi": True},
            },
        )
        rpc.send({"method": "initialized", "params": {}})
        # The app server edits only the private copy, refreshed on each backend launch.
        for name in ROOT_SKILLS:
            rpc.call("skills/config/write", {"name": name, "enabled": False})
        if resume:
            resumed = rpc.call("thread/resume", {
                "threadId": thread, "developerInstructions": MESSAGING_RULE, "excludeTurns": True,
            })
            thread = resumed.get("thread", {}).get("id", thread)
            record_settings(state, resumed)
            # Only an interrupted delivery needs history items to verify the client ID.
            inflight = state.get("inflight")
            turns = rpc.call(
                "thread/turns/list",
                {"threadId": thread, "limit": 10 if inflight else 1, "sortDirection": "desc",
                 "itemsView": "summary" if inflight else "notLoaded"},
            ).get("data", [])
            known = set()
            turn = None
            for history_turn in turns:
                if history_turn.get("status") == "inProgress":
                    turn = history_turn.get("id")
                    state["lastTurnId"] = turn
                known.update(
                    item["clientId"] for item in history_turn.get("items", []) if item.get("clientId")
                )
            if inflight:
                if inflight["id"] not in known:
                    raise RuntimeError("steer delivery is uncertain; inspect history before retrying")
                confirm_steer(job, state)
            persist()
        else:
            p = {"cwd": state["cwd"], "sandbox": state["sandbox"], "developerInstructions": MESSAGING_RULE}
            if state.get("model"):
                p["model"] = state["model"]
            if state.get("config"):
                p["config"] = state["config"]
            started = rpc.call("thread/start", p)
            thread = started["thread"]["id"]
            record_settings(state, started)
            persist()
        if compact:
            awaiting = True
            rpc.call("thread/compact/start", {"threadId": thread})
            log(job, "compact_started")
        if prompt:
            send(prompt)
        while True:
            m = rpc.events.popleft() if rpc.events else rpc.read(POLL)
            if m and m.get("eof"):
                raise RuntimeError("app-server closed stdout")
            if m:
                method, p = m.get("method"), m.get("params") or {}
                item = p.get("item") or {}
                # App-server also emits native subagent events on this connection.
                # Only the managed thread owns this job's lifecycle and peer messages.
                if ("id" not in m and method not in ("account/rateLimits/updated", "serverRequest/resolved")
                        and p.get("threadId") != thread):
                    method = None
                if method == "thread/tokenUsage/updated":
                    usage[p.get("turnId")] = p.get("tokenUsage", {})
                    context = ((p.get("tokenUsage") or {}).get("last") or {}).get("inputTokens")
                    if type(context) is int and context >= 0:  # one request's prompt is the thread's context
                        state["contextTokens"] = context
                elif method == "account/rateLimits/updated":
                    quota_pressure.feed(job, state, quota_pressure.codex(
                        [p.get("rateLimits")], state.get("resolvedModel") or state.get("model"), time.time()))
                elif method == "thread/settings/updated" and p.get("threadId") == thread:
                    settings = p.get("threadSettings") or {}
                    record_settings(state, {"model": settings.get("model"),
                                            "reasoningEffort": settings.get("effort")})
                    log(job, "effort_observed", turnId=turn, effort=state.get("effectiveEffort"),
                        source="codex_settings")
                    persist()
                elif method == "turn/started":
                    started_turn = (p.get("turn") or {}).get("id")
                    # RPC recovery can read a newer turn before buffered notifications drain.
                    if started_turn and (turn is None or turn == started_turn):
                        turn = started_turn
                        state["lastTurnId"] = turn
                        persist()
                elif method == "item/started" and item.get("type") == "commandExecution":
                    log(job, "command_start", turnId=p.get("turnId"), itemId=item.get("id"),
                        command=item.get("command"))
                elif method == "item/completed" and item.get("type") == "agentMessage":
                    text = item.get("text", "")
                    urgent = text.lstrip().upper().startswith("URGENT:")
                    routed = text.lstrip()[7:].lstrip() if urgent else text
                    log(
                        job,
                        "message",
                        level="urgent" if urgent else "info",
                        turnId=p.get("turnId"),
                        text=routed,
                    )
                    route_to_peers(job, routed)
                elif method == "item/completed" and item.get("type") == "commandExecution":
                    log(
                        job,
                        "command_end",
                        itemId=item.get("id"),
                        turnId=p.get("turnId"),
                        status=item.get("status"),
                        exitCode=item.get("exitCode"),
                    )
                elif method == "item/completed" and item.get("type") == "contextCompaction":
                    log(job, "compacted", turnId=p.get("turnId"))
                    state.pop("contextTokens", None)  # unknown until the next request reports it
                elif method == "serverRequest/resolved":
                    inputs.cancel(p.get("requestId"))
                elif method == "turn/completed":
                    t = p.get("turn") or {}
                    log(
                        job,
                        "turn_completed",
                        level="info" if compact else None,
                        turnId=t.get("id"),
                        status=t.get("status"),
                        error=t.get("error"),
                        usage=usage.get(t.get("id")),
                        **({"purpose": "compact"} if compact else {}),
                    )
                    awaiting = False
                    read_quota(rpc, job, state)
                    if turn == t.get("id"):
                        inputs.clear()
                        turn = None
                        persist()
                elif method == "item/tool/requestUserInput" and "id" in m and p.get("threadId") == thread:
                    try:
                        form = worker_input.answers_for(p.get("questions", []), "id")
                    except (TypeError, KeyError, ValueError):
                        answer_question(rpc, m["id"], [], "reject", None)
                    else:
                        inputs.add(m["id"], "form", form, ["answer", "reject"],
                                   lambda action, answer, identifier=m["id"], keys=form["answerKeys"]:
                                   answer_question(rpc, identifier, keys, action, answer))
                elif method == "mcpServer/elicitation/request" and "id" in m and p.get("threadId") == thread:
                    worker_input.elicitation(inputs, m["id"], p, lambda result, identifier=m["id"]:
                                             rpc.send({"id": identifier, "result": result}))
                elif method and "id" in m:
                    if method == "item/permissions/requestApproval":
                        rpc.send({"id": m["id"], "result": {"permissions": {}}})
                    elif "requestApproval" in method:
                        log(
                            job,
                            "approval_declined",
                            requestId=str(m["id"]),
                            turnId=p.get("turnId"),
                            command=p.get("command"),
                        )
                        rpc.send({"id": m["id"], "result": {"decision": "decline"}})
                    else:
                        rpc.send({"id": m["id"], "error": {"code": -32601, "message": "unsupported request"}})
            inputs.poll(lambda identifier, request: inbox_answer(job, identifier, request))
            if (Path(job) / "stop").exists() or (Path(job) / "interrupt").exists():
                marker = "stop" if (Path(job) / "stop").exists() else "interrupt"
                (Path(job) / marker).unlink(missing_ok=True)
                if turn:
                    rpc.call("turn/interrupt", {"threadId": thread, "turnId": turn})
                    inputs.clear()
                if marker == "stop":
                    log(job, "stopped")
                    return
            if turn and time.monotonic() - quota_read >= QUOTA_READ:
                quota_read = time.monotonic()
                read_quota(rpc, job, state)
            if not compact:
                poll_steers(job, send, known, state)
                known = None
            if (
                not turn
                and not awaiting
                and not inputs.pending
                and (compact or not list((Path(job) / "steer").glob("[0-9]*.md")))
            ):
                return
    except Exception as exc:
        log(job, "error", message=str(exc))
        raise
    finally:
        inputs.clear()
        rpc.close()
        sync_auth(job)
        runner_finished(state, path)
