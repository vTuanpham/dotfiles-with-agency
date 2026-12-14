"""Owner replies for native requests held by a Bridge runner's stdio connection."""

import json
import math
import os
import time
import uuid
from pathlib import Path

from .core import atomic_save, load_state, log, state_lock
from .peers import message_fields
from .status_activity import running

FILE = ".worker-input.json"
TIMEOUT = 120


def answers_for(questions, key):
    keys = [item[key] for item in questions]
    if (not keys or any(type(item) is not str or not item.strip() for item in keys)
            or len(set(keys)) != len(keys)):
        raise ValueError("invalid native question keys")
    return {"questions": questions, "answerKeys": keys}


def check_answer(request, answer):
    if not isinstance(answer, dict) or len(answer) > 50:
        raise ValueError("expected an object of answer fields")
    if "answerKeys" in request:
        if set(answer) != set(request["answerKeys"]):
            raise ValueError("provide an answer for every listed key")
        for value in answer.values():
            values = value if isinstance(value, list) else [value]
            if not values or any(not isinstance(item, str) or not item.strip() for item in values):
                raise ValueError("question answers must be text or a nonempty list of text values")
    else:
        schema = request["schema"]
        fields = schema["properties"]
        if answer.keys() - fields.keys() or not set(schema.get("required", [])) <= answer.keys():
            raise ValueError("provide the required native form fields")
        for key, value in answer.items():
            field = fields[key]
            types = {"boolean": (bool,), "integer": (int,), "number": (int, float), "string": (str,),
                     "array": (list,)}
            if (type(value) not in types.get(field.get("type"), ())
                    or type(value) is float and not math.isfinite(value)
                    or "enum" in field and value not in field["enum"]):
                raise ValueError(f"invalid value for form field {key}")
            if isinstance(value, list) and any(type(item) is not str for item in value):
                raise ValueError(f"expected a list of text values for form field {key}")


def form_schema(schema):
    if not isinstance(schema, dict) or schema.get("type") != "object":
        raise ValueError("expected a native object form")
    fields = schema.get("properties")
    if not isinstance(fields, dict) or not 1 <= len(fields) <= 50:
        raise ValueError("invalid native form fields")
    if any(not isinstance(field, dict) or field.get("format") in {"password", "secret"}
           or field.get("type") not in {"boolean", "integer", "number", "string", "array"}
           for field in fields.values()):
        raise ValueError("unsupported native form field")
    required = schema.get("required", [])
    if (not isinstance(required, list)
            or any(not isinstance(key, str) or key not in fields for key in required)):
        raise ValueError("invalid required form fields")
    return schema


def elicitation(requests, native_id, params, send):
    if params.get("mode") == "form":
        try:
            schema = form_schema(params.get("requestedSchema"))
        except ValueError:
            pass
        else:
            requests.add(native_id, "form", {"message": params.get("message"), "schema": schema},
                         ["answer", "reject"], lambda action, answer: send(
                             {"action": "accept", "content": answer} if action == "answer"
                             else {"action": "decline"}))
            return
    send({"action": "decline"})


def invalid_constant(value):
    raise ValueError(f"invalid JSON value: {value}")


def control(job, identifier, decision, answer):
    with state_lock(job):
        state = load_state(job)
        if not running(state):
            raise ValueError("worker has no active runner")
        path = job / FILE
        data = json.loads(path.read_text()) if path.exists() else {}
        entries = data.get("pending", {}) if data.get("pid") == state.get("runnerPid") else {}
        now = time.monotonic()
        entries = {key: item for key, item in entries.items() if item["deadline"] > now}
        if identifier is None:
            if decision is not None or answer is not None:
                raise ValueError("an input ID is required to reply")
            print(json.dumps([{**{key: item[key] for key in ("kind", "request")},
                               "remainingSeconds": math.ceil(item["deadline"] - now),
                               "actions": ["--deny" if action == "reject" else "--" + action
                                           for action in item["actions"]]}
                              for item in entries.values() if "reply" not in item], indent=2))
            return
        item = entries.get(identifier)
        if item is None or "reply" in item:
            raise ValueError("worker input is no longer pending")
        action = "answer" if answer is not None else decision
        if action not in item["actions"]:
            raise ValueError(f"available actions: {', '.join(item['actions'])}")
        content = json.loads(answer, parse_constant=invalid_constant) if action == "answer" else None
        if action == "answer":
            check_answer(item["request"], content)
        item["reply"] = [action, content]
        atomic_save(path, data)
    print(f"Reply submitted to the live worker for {identifier}")


class Requests:
    def __init__(self, job):
        self.job = Path(job)
        self.path = self.job / FILE
        self.pid = os.getpid()
        self.pending = {}

    def read(self):
        data = json.loads(self.path.read_text()) if self.path.exists() else {}
        return data.get("pending", {}) if data.get("pid") == self.pid else {}

    def save(self, entries):
        if entries:
            atomic_save(self.path, {"pid": self.pid, "pending": entries})
        else:
            self.path.unlink(missing_ok=True)

    def add(self, native_id, kind, request, actions, reply, *, timeout=TIMEOUT):
        native_id = str(native_id)
        if native_id in self.pending:
            return
        identifier = uuid.uuid4().hex
        display = {"id": identifier, **request}
        deadline = time.monotonic() + timeout
        with state_lock(self.job):
            entries = self.read()
            entries[identifier] = {"kind": kind, "request": display, "actions": actions, "deadline": deadline}
            self.save(entries)
            self.pending[native_id] = identifier, deadline, reply
        details = {}
        if "questions" in request:
            questions = request["questions"]
            details = {"questions": questions, **message_fields(
                json.dumps(questions, ensure_ascii=False, separators=(",", ":")))}
        log(self.job, "question", inputId=identifier, requestId=native_id,
            question=(f"Worker {kind} pending ({timeout}s). "
                      f"Run agent-bridge input {self.job.parent.name}/{self.job.name}"),
            **details)

    def cancel(self, native_id):
        native_id = str(native_id)
        entry = self.pending.pop(native_id, None)
        if entry is None:
            return
        identifier, _, _ = entry
        with state_lock(self.job):
            entries = self.read()
            entries.pop(identifier, None)
            self.save(entries)
        log(self.job, "question_answered", inputId=identifier, requestId=str(native_id))

    def poll(self, fallback=None):
        for native_id, (identifier, deadline, reply) in list(self.pending.items()):
            with state_lock(self.job):
                entries = self.read()
                item = entries.get(identifier, {})
                response = item.get("reply")
                expired = time.monotonic() >= deadline
                if response is None and fallback is not None and not expired:
                    response = fallback(native_id, item.get("request", {}))
                if response is None and not expired:
                    continue
                entries.pop(identifier, None)
                self.save(entries)
            reply(*(response if response is not None else ("timeout", None)))
            self.pending.pop(native_id)
            log(self.job, "question_answered", inputId=identifier, requestId=native_id)
            if response is None:
                log(self.job, "question_timeout", requestId=native_id)

    def clear(self):
        for native_id in list(self.pending):
            self.cancel(native_id)
