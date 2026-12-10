"""Drive a private OpenCode worker without the headless client's automatic replies."""

import argparse
import json
import os
import select
import subprocess
import sys
import threading
import uuid
from functools import partial
from urllib.parse import urlencode, urlsplit

from agent_bridge.opencode_http import NativeMessagePending, events, native_request, session_path


def emit(**record):
    print(json.dumps(record, ensure_ascii=False), flush=True)


def belongs_to(call, session, known):
    visited = set()
    while session not in known:
        if session in visited or len(visited) >= 32:
            raise ValueError("invalid OpenCode session ancestry")
        visited.add(session)
        try:
            session = call("GET", session_path(session)).get("parentID")
        except NativeMessagePending:
            session = None
    owned = known[session]
    known.update(dict.fromkeys(visited, owned))
    return owned


def turn(url, args):
    call = partial(native_request, url, os.environ["OPENCODE_PASSWORD"], timeout=15)
    session = args.session
    if not session:
        session = call("POST", "/api/session", {"title": args.title})["id"]
    path = session_path(session)
    emit(type="session", sessionID=session)
    if args.model:
        model, _, variant = args.model.partition("#")
        provider, delim, model = model.partition("/")
        if not delim or not provider or not model:
            raise ValueError("OpenCode requires provider/model")
        call("POST", path + "/model", {"model": {
            "providerID": provider, "id": model, **({"variant": variant} if variant else {}),
        }})

    text = json.loads(sys.stdin.readline())
    if not isinstance(text, str) or not text.strip():
        raise ValueError("missing OpenCode prompt")
    message = "msg_" + uuid.uuid4().hex
    tool_calls, owned = {}, {session: True, None: False, "global": False}
    opened, delivered, settled = set(), False, False
    jobs_path = "/api/experimental/job?" + urlencode({"sessionID": session, "descendants": "true"})
    with events(url, os.environ["OPENCODE_PASSWORD"]) as stream:
        if next(stream, {}).get("type") != "server.connected":
            raise RuntimeError("OpenCode event stream disconnected before sending the prompt")
        receipt = call("POST", path + "/prompt", {"id": message, "text": text, "delivery": "steer"})
        if receipt.get("id") != message or receipt.get("sessionID") != session:
            raise ValueError("invalid OpenCode prompt receipt")
        since = receipt["time"]["created"]
        for event in stream:
            kind, data = event.get("type"), event.get("data", {})
            sid = data.get("sessionID")
            if kind in {"permission.asked", "form.created"}:
                request = data if kind == "permission.asked" else data["form"]
                identifier = request["id"]
                if belongs_to(call, request.get("sessionID"), owned) and identifier not in opened:
                    opened.add(identifier)
                    emit(bridge_input={"kind": "permission" if kind == "permission.asked" else "form",
                                       "request": request})
            elif kind in {"permission.replied", "form.replied", "form.cancelled"}:
                identifier = data.get("id") or data.get("requestID")
                if identifier in opened:
                    opened.remove(identifier)
                    emit(bridge_input_closed=identifier)
            if sid == session:
                if kind == "session.inbox.delivered" and data.get("inboxID") == message:
                    delivered = True
                    emit(type="prompt_accepted", sessionID=session)
                if kind == "session.execution.failed":
                    emit(type="error", sessionID=session, error=data["error"])
                    return 1
                if kind == "session.execution.interrupted":
                    return 0
                if delivered:
                    project(event, tool_calls, session)
                    settled |= kind == "session.execution.succeeded"
            if settled and kind in {"session.execution.succeeded", "session.execution.interrupted",
                                     "session.execution.failed", "session.idle", "experimental.job.updated"}:
                jobs = [job for job in call("GET", jobs_path) if job["time"]["started"] >= since]
                active = call("GET", "/api/session/active")
                if not jobs and not any(belongs_to(call, child, owned) for child in active):
                    emit(type="session_completed", sessionID=session)
                    return 0
    raise RuntimeError("OpenCode event stream ended before the turn completed")


def project(event, tools, session):
    kind, data = event["type"], event["data"]
    part = {"messageID": data.get("assistantMessageID")}
    if kind == "session.step.started":
        output = "step_start"
    elif kind == "session.step.ended":
        output = "step_finish"
        part.update(reason=data.get("finish"), tokens=data.get("tokens"), cost=data.get("cost"))
    elif kind == "session.text.ended":
        output = "text"
        part["text"] = data["text"]
    elif kind.startswith("session.tool."):
        key = (part["messageID"], data["id"])
        if kind == "session.tool.input.started":
            tools[key] = {"tool": data["name"]}
            return
        if kind == "session.tool.called":
            tools.setdefault(key, {})["input"] = data["input"]
            return
        if kind not in {"session.tool.success", "session.tool.failed"}:
            return
        output = "tool_use"
        call = tools.pop(key, {})
        result = "\n".join(item.get("text", "") for item in data.get("content", [])
                           if item.get("type") == "text")
        failed = kind == "session.tool.failed"
        part.update(tool=call.get("tool"), state={
            "status": "error" if failed else "completed", "input": call.get("input"),
            "output": result, "error": data.get("error", {}).get("message") if failed else None,
        })
    else:
        return
    emit(type=output, sessionID=session, part=part)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("binary")
    parser.add_argument("--server-only", action="store_true")
    parser.add_argument("-m", dest="model")
    parser.add_argument("--session")
    parser.add_argument("--title")
    args = parser.parse_args()
    server = subprocess.Popen([args.binary, "serve", "--stdio", "--port", "0"],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=sys.stderr.buffer)
    try:
        ready, _, _ = select.select([server.stdout], [], [], 15)
        if not ready:
            raise RuntimeError("OpenCode worker server did not become ready")
        line = server.stdout.readline(65537)
        if len(line) > 65536:
            raise RuntimeError("OpenCode worker server response is too large")
        value = json.loads(line)
        url = value["url"]
        parsed = urlsplit(url)
        if (parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port
                or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment):
            raise ValueError("OpenCode worker server did not bind to loopback")
        emit(bridge_server=url)
        def drain():
            while server.stdout.read(8192):
                pass

        threading.Thread(target=drain, daemon=True).start()
        if args.server_only:
            sys.stdin.buffer.read(1)
            return 0
        code = turn(url, args)
        # Keep the native API available until Bridge confirms any in-flight steer.
        emit(bridge_turn_done=True)
        sys.stdin.read(1)
        return code
    finally:
        try:
            server.stdin.close()
        except BrokenPipeError:
            pass
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print(f"OpenCode worker server failed: {error}", file=sys.stderr)
        sys.exit(1)
