"""AGY's ACP worker transport, including native concurrent-prompt steering."""

import json
import subprocess
import time
from collections import deque
from pathlib import Path

from . import agy, quota_pressure, worker_input
from .codex import Rpc as CodexRpc
from .core import (
    MESSAGING_RULE,
    POLL,
    capped,
    confirm_steer,
    effort_levels,
    log,
    log_turn_started,
    route_to_peers,
    runner_finished,
    runner_started,
    save,
    steer_lock,
    worker_env,
)


class Rpc(CodexRpc):
    def __init__(self, job, state):
        home = Path(job) / "home"
        agy.prepare_permissions(home, state)
        self.err = (Path(job) / "agy.stderr.log").open("a", encoding="utf-8")
        command = ["agy", "acp", "--sandbox", "--disable-telemetry"]
        if state["sandbox"] == "workspace-write":
            for root in state.get("writableRoots", []):
                if root != state["cwd"]:
                    command.extend(["--add-dir", root])
        try:
            self.p = subprocess.Popen(
                capped(command, state),
                cwd=state["cwd"], env=worker_env(job, state=state, HOME=str(home)),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.err,
                bufsize=0, start_new_session=True,
            )
        except Exception:
            self.err.close()
            raise
        self.init_stream()

    def send(self, message):
        super().send({"jsonrpc": "2.0", **message})


def config_value(result, identifier):
    options = result.get("configOptions", [])
    return next((option.get("currentValue") for option in options
                 if isinstance(option, dict) and option.get("id") == identifier), None)


def offered(result, identifier):
    options = next((option.get("options") for option in result.get("configOptions", [])
                    if isinstance(option, dict) and option.get("id") == identifier), None) or []
    if not isinstance(options, list):
        return []
    return [item.get("value") if isinstance(item, dict) else item for item in options]


def configure(rpc, session, result, state):
    for key, option in (("model", "model"), ("effort", "thought_level")):
        requested = state.get(key)
        if requested and config_value(result, option) != requested:
            result = rpc.call("session/set_config_option", {
                "sessionId": session, "configId": option, "value": requested,
            })
            if config_value(result, option) != requested:
                # `agy models` lists CLI names with the level fused on (gemini-3.8-flash-low); an ACP
                # session offers the base model and a separate thought level.
                raise RuntimeError(
                    f"AGY did not confirm requested {key} {requested!r}. This session offers models "
                    f"{offered(result, 'model')} and thought levels {offered(result, 'thought_level')}: "
                    "pass the base model with --effort, not a model name with the level attached."
                )
    for key, option in (("model", "model"), ("effort", "thought_level")):
        if state.get(key) and config_value(result, option) != state[key]:
            raise RuntimeError(f"AGY changed requested {key} while configuring the session")
    record_settings(state, result)
    if isinstance(result.get("configOptions"), list):
        # The reply supersedes config snapshots buffered before it arrived.
        rpc.events = deque(event for event in rpc.events if not (
            event.get("method") == "session/update"
            and (params := event.get("params") or {}).get("sessionId") == session
            and (params.get("update") or {}).get("sessionUpdate") == "config_option_update"
        ))


def record_settings(state, result):
    for field, option in (("resolvedModel", "model"), ("effectiveEffort", "thought_level")):
        value = config_value(result, option)
        state[field] = (value if isinstance(value, str) and value and value == value.strip()
                        and value.isprintable() else None)
    state["effortLevels"] = effort_levels(state, offered(result, "thought_level"))


def reject(rpc, event, job):
    method, params = event.get("method"), event.get("params") or {}
    if method == "session/request_permission":
        options = params.get("options") or []
        option = next((item["optionId"] for item in options if isinstance(item, dict)
                       and item.get("kind") == "reject_once"
                       and isinstance(item.get("optionId"), str) and item["optionId"].strip()), None)
        outcome = ({"outcome": "selected", "optionId": option}
                   if option is not None else {"outcome": "cancelled"})
        rpc.send({"id": event["id"], "result": {"outcome": outcome}})
        tool = params.get("toolCall")
        kind = tool.get("kind") if isinstance(tool, dict) else None
        hint = {
            "execute": "Use native file tools or have the coordinator run the command.",
            "edit": "Check the writable roots before resuming.",
            "read": "Check deny rules and the requested path.",
        }.get(str(kind), "Check native permissions.")
        log(job, "permission_denied", level="urgent", message=f"AGY approval declined. {hint}")
    elif method in {"session/request_elicitation", "elicitation/create"}:
        rpc.send({"id": event["id"], "result": {"action": "decline"}})
        log(job, "question", level="urgent", message="AGY requested input; resume with an answer")
    else:
        rpc.send({"id": event["id"], "error": {"code": -32601, "message": "Method not supported"}})


def read_approval(state, params):
    # ACP's allow_once says nothing about sandbox scope. AGY can bypass its deny rules after approval.
    tool = params.get("toolCall")
    if (state.get("deny") or params.get("subject") or not isinstance(tool, dict)
            or tool.get("kind") != "read" or tool.get("name") not in (None, "read_file", "view_file")):
        return None
    choices = [option["optionId"] for option in params.get("options") or []
               if isinstance(option, dict) and option.get("kind") == "allow_once"
               and isinstance(option.get("optionId"), str) and option["optionId"]]
    return choices[0] if len(choices) == 1 else None


def flush_message(job, texts):
    message = "".join(texts).strip()
    texts.clear()
    if message:
        urgent = message.upper().startswith("URGENT:")
        message = message[7:].lstrip() if urgent else message
        log(job, "message", level="urgent" if urgent else "info", text=message)
        route_to_peers(job, message)


def checkpoints(job, session):
    transcript = agy.transcript_path(job, session).with_name("transcript_full.jsonl")
    try:
        with transcript.open(encoding="utf-8") as stream:
            rows = (json.loads(line) for line in stream if line.strip())
            return {(row["step_index"], row["created_at"]) for row in rows
                    if row.get("type") == "CHECKPOINT" and row.get("source") == "SYSTEM"
                    and row.get("status") == "DONE"}
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise RuntimeError("AGY checkpoint history is unavailable; cannot confirm compaction") from error


def compact_session(job, state, path):
    session = state.get("conversationId")
    if not session or state.get("inflight"):
        raise RuntimeError("AGY compact requires an existing session with no uncertain delivery")
    rpc = Rpc(job, state)
    try:
        runner_started(state, path)
        init = rpc.call("initialize", {"protocolVersion": 1, "clientCapabilities": {
            "fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False,
        }})
        if init.get("protocolVersion") != 1:
            raise RuntimeError("AGY ACP protocol version is unsupported")
        result = rpc.call("session/resume", {"sessionId": session, "cwd": state["cwd"], "mcpServers": []})
        configure(rpc, session, result, state)
        save(path, state)
        deadline = time.monotonic() + 3
        advertised = False
        while time.monotonic() < deadline:
            event = rpc.events.popleft() if rpc.events else rpc.read(deadline - time.monotonic())
            if not event:
                break
            if event.get("eof"):
                raise RuntimeError("AGY ACP disconnected during command discovery")
            params = event.get("params") or {}
            update = params.get("update") or {}
            if (event.get("method") == "session/update" and params.get("sessionId") == session
                    and update.get("sessionUpdate") == "available_commands_update"):
                advertised = any(item.get("name") == "compact" for item in update.get("availableCommands", [])
                                 if isinstance(item, dict))
                break
        if not advertised:
            raise RuntimeError("AGY ACP did not advertise compact")
        previous = checkpoints(job, session)
        log(job, "compact_started")
        result = rpc.call("session/prompt", {"sessionId": session, "prompt": [
            {"type": "text", "text": "/compact"}]})
        if result.get("stopReason") != "end_turn":
            raise RuntimeError("AGY compaction did not complete")
        if not checkpoints(job, session) - previous:
            raise RuntimeError("AGY did not confirm compaction with a new checkpoint")
        log(job, "compacted")
        state.pop("contextTokens", None)  # unknown until the next request reports it
        print("compacted")
    finally:
        try:
            rpc.close()
        finally:
            runner_finished(state, path)


def run(job, state, path, prompt, resume=False, compact=False):
    job = Path(job)
    if compact:
        return compact_session(job, state, path)
    if "gpt-oss" in (state.get("model") or "").lower():
        raise RuntimeError("GPT-OSS models are excluded; pick a Gemini or Claude model")
    if resume and not state.get("conversationId"):
        raise RuntimeError("AGY session ID is missing; refusing to start a new session")
    if not resume:
        agy.build_home(job, state)
    if marker := state.get("inflight"):
        transcript = agy.transcript_path(job, state["conversationId"]).with_name("transcript_full.jsonl")
        source = job / "steer" / marker["file"]
        if not source.exists():
            source = source.parent / "sent" / source.name
        raise RuntimeError(
            f"AGY steer delivery is uncertain. Compare {source} with {transcript}. "
            f"After checking, run agent-bridge resolve-steer {job.parent.name}/{job.name} "
            f"{Path(marker['file']).stem} sent if delivered, or use retry if missed. Resume if needed."
        )
    rpc = Rpc(job, state)
    try:
        runner_started(state, path)
    except Exception:
        rpc.close()
        raise
    reason, turns_done, permission_denied = "normal", 0, False
    inputs = worker_input.Requests(job)
    session = None
    pending, texts, echo, awaiting_echo = {}, [], "", {}
    active_tools = {}
    queue_dir = job / "steer"
    queue_dir.mkdir(exist_ok=True)
    try:
        init = rpc.call("initialize", {"protocolVersion": 1, "clientCapabilities": {
            "fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False,
            "elicitation": {"form": {}},
        }})
        if init.get("protocolVersion") != 1:
            raise RuntimeError("AGY ACP protocol version is unsupported")
        session = state.get("conversationId") if resume else None
        if session:
            result = rpc.call("session/resume", {"sessionId": session, "cwd": state["cwd"], "mcpServers": []})
        else:
            result = rpc.call("session/new", {"cwd": state["cwd"], "mcpServers": []})
            session = result.get("sessionId")
            if not isinstance(session, str) or not session:
                raise RuntimeError("AGY ACP did not return a session ID")
            state["conversationId"] = session
        configure(rpc, session, result, state)
        save(path, state)
        log(job, "thread_started", conversationId=session, model=state.get("model"))
        try:
            offset = agy.transcript_path(job, session).stat().st_size
        except OSError:
            offset = 0
        monitor = {"at": time.monotonic(), "offset": offset, "seen": False, "hidden": 0}

        def send(text, filename=None):
            rpc.seq += 1
            identifier = f"prompt-{rpc.seq}"
            pending[identifier] = filename
            awaiting_echo[identifier] = text
            rpc.send({"id": identifier, "method": "session/prompt", "params": {
                "sessionId": session, "prompt": [{"type": "text", "text": text}],
            }})
            state["activeTurnId"] = identifier
            log_turn_started(job, state, identifier)
            save(path, state)

        def accept_prompt(identifier, filename):
            if filename and (state.get("inflight") or {}).get("file") == filename:
                confirm_steer(job, state)
                (queue_dir / filename).with_suffix(".queue").unlink(missing_ok=True)
            log(job, "prompt_accepted", turnId=identifier)

        def reply_permission(event, action, option=None):
            nonlocal permission_denied
            if action == "once":
                rpc.send({"id": event["id"], "result": {"outcome": {
                    "outcome": "selected", "optionId": option,
                }}})
            else:
                reject(rpc, event, job)
                permission_denied = True

        if (job / "stop").exists():
            (job / "stop").unlink()
            log(job, "stopped")
            reason = "stopped"
            return
        if prompt:
            if not resume:
                rules = agy.AGY_RULE
                if state.get("sandbox") == "read-only":
                    rules += " This job is read-only. Use read_file and ask the coordinator for shell checks."
                prompt = f"{MESSAGING_RULE}\n\n{rules}\n\n---\n\n{prompt}"
            send(prompt)
        cancelling = False
        while True:
            if (job / "stop").exists():
                (job / "stop").unlink()
                log(job, "stopped")
                reason = "stopped"
                return
            if (job / "interrupt").exists():
                (job / "interrupt").unlink()
                if pending:
                    cancelling = True
                    rpc.send({"method": "session/cancel", "params": {"sessionId": session}})
                    inputs.clear()
                    log(job, "interrupt_sent")
            if not state.get("inflight") and not cancelling:
                with steer_lock(job):
                    candidate = next((p for p in sorted(queue_dir.glob("[0-9]*.md"))
                                      if p.stem.isdecimal() and not p.is_symlink()
                                      and (not pending or not p.with_suffix(".queue").exists())), None)
                    if candidate:
                        text = candidate.read_text(encoding="utf-8").strip()
                        if not text:
                            raise ValueError("AGY steer is empty")
                        state["inflight"] = {"id": f"steer-{candidate.stem}", "file": candidate.name}
                        save(path, state)
                        send(text, candidate.name)
            if not pending and not state.get("inflight") and not list(queue_dir.glob("[0-9]*.md")):
                break
            agy.burn_check(job, state, monitor)
            quota_pressure.sample_agy(job, state, monitor)
            event = rpc.events.popleft() if rpc.events else rpc.read(POLL)
            if event is None:
                inputs.poll()
                continue
            if event.get("eof"):
                raise RuntimeError("AGY ACP disconnected; pending delivery may be uncertain")
            if "method" in event and "id" in event:
                params = event.get("params") or {}
                request_session = params.get("sessionId")
                if request_session is not None and request_session != session:
                    raise ValueError("AGY ACP request belongs to another session")
                method = event["method"]
                if method == "session/request_permission":
                    # ACP can reference an earlier tool call by ID alone.
                    tool = params.get("toolCall")
                    if isinstance(tool, dict) and set(tool) == {"toolCallId"}:
                        identifier = tool["toolCallId"]
                        if isinstance(identifier, str) and identifier in active_tools:
                            params["toolCall"] = active_tools[identifier]
                if (method == "session/request_permission" and request_session == session
                        and (option := read_approval(state, params)) is not None):
                    tool = params.get("toolCall") or {}
                    details = {key: tool[key] for key in ("name", "title", "kind", "locations", "rawInput")
                               if key in tool}
                    inputs.add(event["id"], "permission", details, ["once", "reject"],
                               lambda action, answer, request=event, choice=option:
                               reply_permission(request, action, choice))
                elif (method in {"session/request_elicitation", "elicitation/create"}
                      and request_session == session):
                    if method == "session/request_elicitation":
                        params = {"mode": "form", **params}
                    if params.get("mode") == "form":
                        worker_input.elicitation(
                            inputs, event["id"], params,
                            lambda result, identifier=event["id"]:
                            rpc.send({"id": identifier, "result": result}),
                        )
                    else:
                        rpc.send({"id": event["id"], "error": {
                            "code": -32602, "message": "Unsupported input mode",
                        }})
                elif method == "session/request_permission":
                    reply_permission(event, "reject")
                else:
                    reject(rpc, event, job)
            elif event.get("method") == "$/cancel_request":
                inputs.cancel((event.get("params") or {}).get("requestId"))
            elif event.get("method") == "session/update":
                params = event.get("params") or {}
                if params.get("sessionId") != session:
                    continue
                update = params.get("update") or {}
                kind = update.get("sessionUpdate")
                monitor["seen"] = True
                content = update.get("content") or {}
                text = content.get("text") if isinstance(content, dict) else None
                if kind == "config_option_update":
                    record_settings(state, update)
                    log(job, "effort_observed", turnId=state.get("activeTurnId"),
                        effort=state.get("effectiveEffort"), source="agy_config")
                    save(path, state)
                elif kind == "user_message_chunk" and isinstance(text, str):
                    flush_message(job, texts)
                    if awaiting_echo:
                        identifier = next(iter(awaiting_echo))
                        expected = awaiting_echo[identifier]
                        echo += text
                        if echo == expected:
                            awaiting_echo.pop(identifier)
                            accept_prompt(identifier, pending[identifier])
                            echo = ""
                        elif not expected.startswith(echo):
                            echo = ""
                elif kind == "agent_message_chunk" and isinstance(text, str):
                    texts.append(text)
                elif kind in {"tool_call", "tool_call_update"}:
                    status = update.get("status")
                    tool_id = update.get("toolCallId")
                    if isinstance(tool_id, str) and tool_id:
                        if status in {"completed", "failed", "cancelled"}:
                            active_tools.pop(tool_id, None)
                        elif kind == "tool_call" or tool_id in active_tools:
                            if kind == "tool_call":
                                active_tools[tool_id] = {}
                            for key in ("name", "title", "kind", "locations", "rawInput"):
                                if key in update:
                                    active_tools[tool_id][key] = update[key]
                    if kind == "tool_call":
                        flush_message(job, texts)
                        log(job, "command_start", tool=update.get("title") or "tool",
                            stepId=update.get("toolCallId"))
                    if status in {"completed", "failed", "cancelled"}:
                        log(job, "command_end", status=status, stepId=update.get("toolCallId"))
            elif event.get("id") in pending:
                identifier = event["id"]
                filename = pending.pop(identifier)
                if not pending:
                    inputs.clear()
                    active_tools.clear()
                if identifier == next(iter(awaiting_echo), None):
                    echo = ""
                awaiting = awaiting_echo.pop(identifier, None) is not None
                if "error" in event:
                    message = event["error"].get("message", "unknown error")
                    raise RuntimeError(f"AGY ACP prompt failed: {message}")
                result = event.get("result") or {}
                stop = result.get("stopReason")
                if stop not in {"end_turn", "max_tokens", "max_turn_requests", "refusal", "cancelled"}:
                    raise ValueError("AGY ACP returned an invalid prompt receipt")
                flush_message(job, texts)
                # AGY can process a prompt without streaming a user-message echo.
                if awaiting and stop in {"end_turn", "max_tokens", "max_turn_requests"}:
                    accept_prompt(identifier, filename)
                if not pending:
                    cancelling = False
                    status = ("denied" if permission_denied else "completed") if stop == "end_turn" else (
                        "failed" if stop == "refusal" else stop)
                    log(job, "turn_completed", status=status, usage=result.get("usage"),
                        error="AGY refused the request" if stop == "refusal" else None)
                    turns_done += 1
                    permission_denied = False
                    state["activeTurnId"] = None
                    save(path, state)
                if filename and (state.get("inflight") or {}).get("file") == filename:
                    raise RuntimeError(f"AGY ended the prompt ({stop}) before confirming steer delivery; "
                                       "inspect the native session")
            inputs.poll()
    except Exception as error:
        reason = "error"
        log(job, "error", message=str(error))
        raise
    finally:
        inputs.clear()
        state["activeTurnId"] = None
        try:
            rpc.close()
        except (OSError, subprocess.SubprocessError):
            pass
        log(job, "runner_exit", reason=reason, turnsDone=turns_done)
        runner_finished(state, path)
