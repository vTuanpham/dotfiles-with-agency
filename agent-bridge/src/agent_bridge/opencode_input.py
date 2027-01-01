"""Expose pending native OpenCode forms and permission requests to the Bridge owner."""

import json
import re

from .core import ROOT_SKILLS, atomic_save, load_state, log
from .opencode_http import NativeMessagePending, native_request, session_path
from .status_activity import running

FILE = ".opencode-input.json"
WEB_TOOLS = ("webfetch", "websearch")


def rules(specs, effect):
    result = []
    for spec in specs:
        match = re.fullmatch(r"([A-Za-z0-9_-]+)(?:\(([^\r\n]+)\))?", spec)
        if match is None or len(spec) > 4096 or not spec.isprintable():
            raise ValueError("OpenCode permission must be ACTION or ACTION(PATTERN)")
        action, resource = match.groups()
        result.append({"action": action, "resource": resource or "*", "effect": effect})
    return result


def config(state):
    ruleset = [{"action": action, "resource": "*", "effect": "ask"} for action in WEB_TOOLS]
    ruleset += rules(state.get("allow", []), "allow") + rules(state.get("deny", []), "deny")
    ruleset += rules([f"skill({name})" for name in ROOT_SKILLS], "deny")
    if state["sandbox"] != "read-only":
        return {"permissions": ruleset}
    protected = ("edit", "shell", *WEB_TOOLS)
    ruleset += rules(protected, "deny")
    return {"permissions": ruleset, "policies": [
        {"action": "tool.use", "resource": f"{action}:*", "effect": "deny"} for action in protected
    ]}


def request_path(kind, request):
    identifier = request["id"]
    if (kind not in {"permission", "form"} or not isinstance(identifier, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", identifier)):
        raise ValueError("invalid OpenCode input identifier")
    return f"{session_path(request['sessionID'])}/{kind}/{identifier}"


def publish(job, connection, pending, event, state):
    if "bridge_input" in event:
        item = event["bridge_input"]
        request = item["request"]
        kind, identifier = item["kind"], request["id"]
        path = request_path(kind, request)
        if kind == "form" and preapproved_provider_choice(request, state):
            try:
                native_request(connection["url"], connection["password"], "POST", path + "/reply",
                               {"answer": {"choice": "allow"}})
            except NativeMessagePending:
                return
            except (OSError, ValueError, RuntimeError):
                pass  # Leave an unresolved request visible to the root.
            else:
                return
        display = {key: request[key] for key in ("id", "sessionID", "action", "resources", "save", "title",
                                                  "fields") if key in request}
        pending[identifier] = {"kind": kind, "request": display}
        atomic_save(job / FILE, {**connection, "pending": pending})
        detail = (f"{request['action']} {json.dumps(request['resources'], ensure_ascii=True)}"
                  if kind == "permission" else json.dumps(request["title"], ensure_ascii=True))
        log(job, "question", inputId=identifier,
            question=f"OpenCode {kind}: {detail[:200]}. Run agent-bridge input {job.parent.name}/{job.name}")
    else:
        identifier = event["bridge_input_closed"]
        close(job, connection, pending, identifier)


def preapproved_provider_choice(request, state):
    metadata = request.get("metadata") or {}
    if metadata.get("kind") != "websearch.provider" or state["sandbox"] != "workspace-write":
        return False
    fields = request["fields"]
    if len(fields) != 1 or fields[0]["key"] != "choice" or fields[0]["type"] != "string":
        return False
    choices = {option["value"] for option in fields[0].get("options", [])}
    if choices != {"allow", "choose", "disable"}:
        return False
    grant = {"action": "websearch", "resource": "*"}
    return ({**grant, "effect": "allow"} in rules(state.get("allow", []), "allow")
            and {**grant, "effect": "deny"} not in rules(state.get("deny", []), "deny"))


def close(job, connection, pending, identifier):
    if pending.pop(identifier, None) is None:
        return
    atomic_save(job / FILE, {**connection, "pending": pending})
    log(job, "question_answered", inputId=identifier)


def control(job, identifier, decision, answer):
    state = load_state(job)
    if state.get("backend") != "opencode":
        raise ValueError("input is supported for OpenCode workers")
    if not running(state):
        raise ValueError("worker has no active runner")
    try:
        active = json.loads((job / FILE).read_text())
    except FileNotFoundError as error:
        if identifier is None and decision is None and answer is None:
            print("[]")
            return
        raise ValueError("OpenCode worker has no pending input") from error
    if active["pid"] != state.get("runnerPid"):
        raise ValueError("OpenCode input has expired")
    url, password = active["url"], active["password"]
    if identifier is None:
        if decision or answer is not None:
            raise ValueError("an input ID is required to reply")
        pending = []
        for item in active["pending"].values():
            actions = ["--answer"] if item["kind"] == "form" else ["--once"]
            if item["kind"] == "permission" and item["request"].get("save"):
                actions.append("--always")
            pending.append({**item, "actions": [*actions, "--deny"]})
        print(json.dumps(pending, ensure_ascii=False, indent=2))
        return
    item = active["pending"].get(identifier)
    if item is None:
        raise ValueError("OpenCode input is no longer pending")
    kind, request = item["kind"], item["request"]
    path = request_path(kind, request)
    try:
        native = native_request(url, password, "GET", path)
        if native.get("id") != identifier or native.get("sessionID") != request["sessionID"]:
            raise ValueError("OpenCode input identity changed")
        if kind == "permission" and decision in {"once", "always", "reject"} and answer is None:
            if decision == "always" and (not native.get("save") or native.get("save") != request.get("save")):
                raise ValueError("OpenCode input has no matching pattern to save; use --once")
            native_request(url, password, "POST", path + "/reply", {"decision": decision})
        elif kind == "form" and decision == "reject" and answer is None:
            native_request(url, password, "DELETE", path)
        elif kind == "form" and decision is None and answer is not None:
            fields = json.loads(answer)
            if not isinstance(fields, dict):
                raise ValueError("form answer must be a JSON object")
            native_request(url, password, "POST", path + "/reply", {"answer": fields})
        else:
            raise ValueError("use --once, --always or --deny for permissions; --answer or --deny for forms")
    except NativeMessagePending as error:
        raise ValueError("OpenCode input is no longer pending") from error
    print(f"OpenCode accepted the reply to {identifier}")
