import json
import os
import select
import shlex
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

from . import quota_pressure, worker_input
from .claude_effort_hook import valid_level
from .core import (
    MESSAGING_RULE,
    POLL,
    REDELIVERED,
    ROOT_SKILLS,
    capped,
    confirm_steer,
    log,
    log_turn_started,
    poll_steers,
    route_to_peers,
    runner_finished,
    runner_started,
    save,
    worker_env,
)


def command(state, job, resume=False):
    cmd = [
        "claude",
        "-p",
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--verbose",
        "--replay-user-messages",
        "--permission-prompts",
        "host",
        "--permission-prompt-tool",
        "stdio",
        "--append-system-prompt",
        MESSAGING_RULE,
    ]
    if state.get("model"):
        cmd += ["--model", state["model"]]
    if state.get("effort"):
        cmd += ["--effort", state["effort"]]
    if resume and state.get("sessionId"):
        cmd += ["--resume", state["sessionId"]]
    write = state["sandbox"] == "workspace-write"
    roots = [p for p in state.get("writableRoots", []) if p != state["cwd"]] if write else []
    sandbox = {"enabled": True, "failIfUnavailable": True, "allowUnsandboxedCommands": False}
    sandbox["filesystem"] = {"allowWrite": roots}
    # dontAsk skips the host callback even for AskUserQuestion.
    cmd += ["--permission-mode", "auto" if write else "default"]
    if not write:
        cmd += ["--disallowedTools", "Edit", "Write", "NotebookEdit"]
    for root in roots:
        cmd += ["--add-dir", root]
    # A settings allow rule WebFetch(domain:*) pre-allows every host for sandboxed commands (sandboxing docs),
    # matching codex workspace-write's full network.
    permissions = {"allow": ["WebFetch(domain:*)"]} if write else {}
    settings = {"sandbox": sandbox, "permissions": permissions, "env": {"CLAUDE_CODE_PLUGIN_DIRS": ""}}
    settings["skillOverrides"] = dict.fromkeys(ROOT_SKILLS, "off")
    hook = " ".join(shlex.quote(str(value)) for value in (
        sys.executable, Path(__file__).with_name("claude_effort_hook.py"), Path(job) / "claude-effort.jsonl"))
    settings["hooks"] = {event: [{"hooks": [{"type": "command", "command": hook}]}]
                         for event in ("PostToolUse", "Stop")}
    settings_path = Path(job) / "claude-settings.json"
    settings_path.write_text(json.dumps(settings), encoding="utf-8")
    cmd += ["--settings", str(settings_path)]
    return cmd


def fallback_served(resolved, usage):
    """(model, output tokens) when most output came from a model other than the session resolved to.

    The runtime fell back (overload, access) without telling the stream.
    Small helper models (a Haiku for titles) write too little to count.
    """
    if not resolved or not isinstance(usage, dict):
        return None
    tokens = {m: u["outputTokens"] for m, u in usage.items()
              if isinstance(u, dict) and type(u.get("outputTokens")) is int and u["outputTokens"] > 0}
    if not tokens:
        return None
    served = max(tokens, key=tokens.get)
    if (served == resolved or tokens[served] * 2 < sum(tokens.values())
            or tokens[served] <= tokens.get(resolved, 0)):
        return None
    return served, tokens[served]


def process(event, state, job, usage_baseline=None, compact=False):
    typ = event.get("type")
    if typ == "system" and event.get("subtype") == "init":
        state["sessionId"] = event.get("session_id", state.get("sessionId", ""))
        if isinstance(event.get("model"), str):
            # The session's requested model; a runtime fallback shows only in usage.
            state["resolvedModel"] = event["model"]
        save(Path(job) / "state.json", state)
        log(job, "thread_started", sessionId=state["sessionId"], model=event.get("model"))
        return False
    elif typ == "system" and event.get("subtype") == "compact_boundary":
        metadata = event["compact_metadata"]
        log(job, "compacted", pre_tokens=metadata["pre_tokens"], trigger=metadata["trigger"])
        state.pop("contextTokens", None)  # unknown until the next request reports it
    elif typ == "assistant":
        activity = False
        usage = (event.get("message") or {}).get("usage")
        if isinstance(usage, dict):  # one request's prompt is the session's context
            parts = [usage.get(k) for k in ("input_tokens", "cache_read_input_tokens",
                                            "cache_creation_input_tokens")]
            if all(type(part) is int and part >= 0 for part in parts if part is not None):
                state["contextTokens"] = sum(part or 0 for part in parts)
        for block in (event.get("message") or {}).get("content", []):
            if block.get("type") == "text":
                text = block.get("text", "").strip()
                if text:
                    urgent = text.lstrip().upper().startswith("URGENT:")
                    routed = text.lstrip()[7:].lstrip() if urgent else text
                    log(
                        job,
                        "message",
                        level="urgent" if urgent else "info",
                        text=routed,
                    )
                    route_to_peers(job, routed)
                    activity = True
            elif block.get("type") == "tool_use":
                name, inp = block.get("name", "tool"), block.get("input") or {}
                log(
                    job,
                    "command_start",
                    tool=name,
                    command=inp.get("command") if name == "Bash" else {"tool": name, "input": inp},
                )
                activity = True
        return False if activity or typ == "assistant" else None
    elif typ == "user":
        # a string is a replayed stdin message (--replay-user-messages); a list carries tool results
        content = (event.get("message") or {}).get("content", "")
        blocks = content if isinstance(content, list) else [{"type": "text", "text": content}]
        for block in blocks:
            if block.get("type") == "tool_result":
                log(job, "command_end", tool_use_id=block.get("tool_use_id"), is_error=block.get("is_error"))
        inflight = state.get("inflight")
        if inflight:
            text = "\n".join(block.get("text", "") for block in blocks if block.get("type") == "text")
            original = (Path(job) / "steer" / inflight["file"]).read_text(encoding="utf-8").strip()
            if text in (original, f"{REDELIVERED}\n{original}"):
                confirm_steer(job, state)
    elif typ == "result":
        idle = event.get("queued_turn_count", 0) == 0
        failed = event.get("is_error") is True or str(event.get("subtype", "")).startswith("error_")
        state["activeTurnId"] = None if idle else state.get("activeTurnId")
        save(Path(job) / "state.json", state)
        log(
            job,
            "turn_completed",
            level="info" if compact else None,
            status="failed" if failed else "completed",
            error=(event.get("errors") or event.get("result") or event.get("subtype")) if failed else None,
            subtype=event.get("subtype"),
            is_error=event.get("is_error"),
            usage=event.get("usage"),
            modelUsage=event.get("modelUsage"),
            total_cost_usd=event.get("total_cost_usd"),
            num_turns=event.get("num_turns"),
            stop_reason=event.get("stop_reason"),
            terminal_reason=event.get("terminal_reason"),
            queued_turn_count=event.get("queued_turn_count"),
            permission_denials=event.get("permission_denials"),
            **({"purpose": "compact"} if compact else {}),
        )
        for denial in event.get("permission_denials", []):
            log(job, "permission_denied", level="urgent", denial=denial)
        usage = event.get("modelUsage")
        totals = ({model: value["outputTokens"] for model, value in usage.items()
                   if isinstance(model, str) and isinstance(value, dict)
                   and type(value.get("outputTokens")) is int and value["outputTokens"] >= 0}
                  if isinstance(usage, dict) else None)
        previous = usage_baseline.get("previous") if usage_baseline is not None else None
        delta = None
        if (totals is not None and len(totals) == len(usage) and previous is not None
                and all(model in totals and totals[model] >= count for model, count in previous.items())):
            delta = {model: {"outputTokens": count - previous.get(model, 0)}
                     for model, count in totals.items()}
        if usage_baseline is not None:
            usage_baseline["previous"] = totals if totals is not None and len(totals) == len(usage) else None
        served = fallback_served(state.get("resolvedModel"), delta)
        if served and served[0] not in state.get("fallbackSeen", []):
            state["fallbackSeen"] = [*state.get("fallbackSeen", []), served[0]][-8:]
            save(Path(job) / "state.json", state)
            log(job, "model_fallback", level="urgent", requested=state["resolvedModel"],
                served=served[0], outputTokens=served[1],
                message=f"Requested {state['resolvedModel']} but {served[0]} wrote this turn's output; "
                        "the runtime fell back and the worker was not told. "
                        "Judge its results as that model's.")
        return idle
    elif typ == "system" and event.get("subtype") in {"task_started", "task_notification", "task_updated"}:
        log(job, event["subtype"], **{k: v for k, v in event.items() if k not in ("type", "subtype")})
    elif typ == "rate_limit_event":
        log(job, "rate_limit_event", **{k: v for k, v in event.items() if k != "type"})
        quota_pressure.feed(job, state, quota_pressure.claude(event, time.time()))
    elif typ == "control_response":
        log(
            job,
            "control_response",
            subtype=event.get("subtype"),
            request_id=event.get("request_id"),
            response=event.get("response"),
        )
    elif typ == "system" and event.get("subtype") == "permission_denied":
        log(
            job,
            "permission_denied",
            level="urgent",
            message=event.get("message"),
            tool_name=event.get("tool_name"),
        )


def control_request(inputs, event, state, send):
    identifier, request = event["request_id"], event["request"]
    if request.get("subtype") != "can_use_tool":
        send({"type": "control_response", "response": {
            "subtype": "error", "request_id": identifier, "error": "Unsupported Bridge control request",
        }})
        return
    tool, payload = request["tool_name"], request["input"]

    def reply(action, answer):
        response = {"behavior": "deny", "message": "The tool request was declined."}
        if action == "once":
            response = {"behavior": "allow", "updatedInput": payload}
        elif action == "answer":
            response = {"behavior": "allow", "updatedInput": {**payload, "answers": answer}}
        send({"type": "control_response", "response": {
            "subtype": "success", "request_id": identifier, "response": response,
        }})

    if tool == "AskUserQuestion":
        try:
            form = worker_input.answers_for(payload.get("questions", []), "question")
        except (TypeError, KeyError, ValueError):
            reply("reject", None)
        else:
            inputs.add(identifier, "form", form, ["answer", "reject"], reply)
    elif state["sandbox"] == "workspace-write" and not payload.get("dangerouslyDisableSandbox"):
        inputs.add(identifier, "permission", {"tool": tool, "input": payload}, ["once", "reject"], reply)
    else:
        reply("reject", None)


def run(job, state, path, prompt, resume=False, compact=False):
    if compact:
        if state.get("activeTurnId"):
            raise RuntimeError("job has an active turn; stop it before compacting")
        if not resume or not state.get("sessionId"):
            raise RuntimeError("claude compact requires an existing session")
        prompt = "/compact"
    if not prompt and not list((Path(job) / "steer").glob("[0-9]*.md")):
        return
    effort_path = Path(job) / "claude-effort.jsonl"
    effort_offset = effort_path.stat().st_size if effort_path.exists() else 0
    state["effectiveEffort"] = None
    state["resolvedModel"] = None
    cmd = command(state, job, resume)
    proc = subprocess.Popen(
        capped(cmd, state),
        cwd=state["cwd"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=(Path(job) / "claude.stderr.log").open("a", encoding="utf-8"),
        env=worker_env(job, state=state),
        bufsize=0,
        start_new_session=True,
    )
    runner_started(state, path)
    inputs = worker_input.Requests(job)
    buf = b""
    idle = False
    message_id = 0
    compacted = False
    usage_baseline = {"previous": None if resume else {}}

    def write(message):
        proc.stdin.write((json.dumps(message) + "\n").encode())
        proc.stdin.flush()

    def send(text, identifier=None):
        nonlocal idle, message_id
        message = {"type": "user", "message": {"role": "user", "content": text}}
        if identifier:
            message["uuid"] = identifier
        write(message)
        message_id += 1
        idle = False
        state["activeTurnId"] = f"turn-{message_id}"
        log_turn_started(job, state, state["activeTurnId"])
        save(path, state)

    stdin_closed = False
    prompt_id = str(uuid.uuid4()) if prompt and not compact else None
    try:
        if not compact and state.get("inflight"):
            poll_steers(job, send, state=state, defer=True, redeliver=True)
        if prompt:
            send(prompt, prompt_id)
            prompt_turn = state["activeTurnId"]
            if compact:
                log(job, "compact_started")
        while True:
            try:
                fd = os.open(effort_path, os.O_RDONLY | os.O_NOFOLLOW)
                with os.fdopen(fd, encoding="utf-8") as observations:
                    observations.seek(effort_offset)
                    while line := observations.readline():
                        if not line.endswith("\n"):
                            break
                        effort_offset = observations.tell()
                        try:
                            observed = json.loads(line)
                        except (ValueError, TypeError):
                            continue
                        if (isinstance(observed, dict) and observed.get("session") == state.get("sessionId")
                                and valid_level(observed.get("effort"))):
                            if state.get("effectiveEffort") != observed["effort"]:
                                state["effectiveEffort"] = observed["effort"]
                                save(path, state)
                                log(job, "effort_observed", turnId=state.get("activeTurnId"),
                                    effort=observed["effort"], source="claude_hook")
            except (OSError, UnicodeError):
                pass
            ready, _, _ = select.select([proc.stdout], [], [], POLL)
            if ready:
                data = os.read(proc.stdout.fileno(), 1 << 20)
                if not data:
                    if not compact and list((Path(job) / "steer").glob("[0-9]*.md")):
                        log(job, "steer_queued", level="urgent", message="resume to deliver")
                        return
                    if not idle:
                        message = f"claude exited mid-turn (code {proc.poll()}); see claude.stderr.log"
                        raise RuntimeError(message)
                    return
                buf += data
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    try:
                        event = json.loads(line)
                        if event.get("type") == "control_request" and not stdin_closed:
                            control_request(inputs, event, state, write)
                            continue
                        if event.get("type") == "control_cancel_request":
                            inputs.cancel(event.get("request_id"))
                            continue
                        if prompt_id and event.get("type") == "user" and event.get("uuid") == prompt_id:
                            log(job, "prompt_accepted", turnId=prompt_turn)
                            prompt_id = None
                        status = process(event, state, job, usage_baseline, compact=compact)
                        if compact:
                            if event.get("type") == "system" and event.get("subtype") == "compact_boundary":
                                compacted = True
                                print(f"compacted: pre_tokens={event['compact_metadata']['pre_tokens']}")
                            elif event.get("type") == "result":
                                if event.get("subtype") != "success" or event.get("is_error"):
                                    reason = (event.get("result") or event.get("errors")
                                              or event.get("subtype"))
                                    raise RuntimeError(f"claude compact failed: {reason}")
                                if not compacted:
                                    reason = event.get("result") or "no compact_boundary event received"
                                    log(job, "compact_noop", text=reason)
                                    print(f"compact: no-op: {reason}")
                        if status is not None:
                            idle = status
                            if idle:
                                inputs.clear()
                    except json.JSONDecodeError:
                        pass
            if (Path(job) / "interrupt").exists():
                (Path(job) / "interrupt").unlink()
                request_id = f"interrupt-{uuid.uuid4().hex}"
                proc.stdin.write(
                    (
                        json.dumps(
                            {
                                "type": "control_request",
                                "request_id": request_id,
                                "request": {"subtype": "interrupt"},
                            }
                        )
                        + "\n"
                    ).encode()
                )
                proc.stdin.flush()
                log(job, "interrupt_sent", request_id=request_id)
                inputs.clear()
            if (Path(job) / "stop").exists():
                (Path(job) / "stop").unlink()
                log(job, "stopped")
                os.killpg(proc.pid, signal.SIGTERM)
                return
            inputs.poll()
            if not compact and not stdin_closed:
                poll_steers(job, send, state=state, defer=True)
            elif not compact and list((Path(job) / "steer").glob("[0-9]*.md")):
                log(job, "steer_queued", level="urgent", message="resume to deliver")
                return
            if idle and not inputs.pending and (compact or not list((Path(job) / "steer").glob("[0-9]*.md"))):
                if not stdin_closed:
                    proc.stdin.close()
                    stdin_closed = True
    except Exception as exc:
        log(job, "error", message=str(exc))
        raise
    finally:
        inputs.clear()
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    log(job, "error", message="claude process group did not exit after SIGKILL")
        state["activeTurnId"] = None
        runner_finished(state, path)
