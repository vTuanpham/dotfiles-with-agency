import json
import os
import sys
from collections import deque

import pytest

from agent_bridge import acknowledgements, agy_acp, claude, cli, core, status_inputs, worker_input


@pytest.fixture
def job(tmp_path, monkeypatch):
    job = tmp_path / "owner/job"
    job.mkdir(parents=True)
    core.save(job / "state.json", {"backend": "claude", "runnerPid": os.getpid()})
    monkeypatch.setattr(worker_input, "running", lambda _: True)
    return job


def test_input_cli_answers_claude_request_without_creating_another_turn(job, monkeypatch, capsys):
    inputs = worker_input.Requests(job)
    sent = []
    question = {"question": "Pick a strategy", "multiSelect": False, "options": [{"label": "Quick"}]}
    request = {"request_id": "native-claude-id", "request": {
        "subtype": "can_use_tool", "tool_name": "AskUserQuestion", "input": {"questions": [question]},
    }}
    claude.control_request(inputs, request, {"sandbox": "read-only"}, sent.append)
    monkeypatch.setattr(cli, "resolve_job", lambda _: job)
    monkeypatch.delenv(core.WORKER_FLAG, raising=False)
    monkeypatch.setattr(sys, "argv", ["agent-bridge", "input", "owner/job"])
    cli.main()
    shown = json.loads(capsys.readouterr().out)[0]
    assert shown["actions"] == ["--answer", "--deny"]
    assert 0 < shown["remainingSeconds"] <= worker_input.TIMEOUT
    identifier = shown["request"]["id"]
    assert identifier != request["request_id"]
    answer = {"Pick a strategy": "Quick"}
    monkeypatch.setattr(sys, "argv", ["agent-bridge", "input", "owner/job", identifier,
                                      "--answer", json.dumps(answer)])
    cli.main()
    inputs.poll()
    assert sent == [{"type": "control_response", "response": {
        "subtype": "success", "request_id": request["request_id"], "response": {
            "behavior": "allow", "updatedInput": {"questions": [question], "answers": answer},
        },
    }}]
    assert not (job / worker_input.FILE).exists()
    with pytest.raises(ValueError, match="no longer pending"):
        worker_input.control(job, identifier, "reject", None)


def test_form_only_returns_values_for_native_fields(job):
    inputs = worker_input.Requests(job)
    sent = []
    worker_input.elicitation(inputs, 12, {"mode": "form", "message": "Select", "requestedSchema": {
        "type": "object", "required": ["choice"],
        "properties": {"choice": {"type": "string", "enum": ["ok"]}},
    }}, sent.append)
    identifier = next(iter(inputs.read()))
    with pytest.raises(ValueError, match="invalid value"):
        worker_input.control(job, identifier, None, '{"choice":"no"}')
    worker_input.control(job, identifier, None, '{"choice":"ok"}')
    inputs.poll()
    assert sent == [{"action": "accept", "content": {"choice": "ok"}}]


def test_worker_question_survives_steer_until_the_native_runner_changes(job):
    inputs = worker_input.Requests(job)
    inputs.add(12, "permission", {}, ["once", "reject"], lambda *_: None)
    core.log(job, "turn_started")
    (job / "steer").mkdir()
    (job / "steer/1.md").write_text("An unrelated steer")

    cache = status_inputs.EventLog("owner/job", "fixture")
    cache.read(job, [])
    evs = [raw for raw, _ in cache.rows]
    assert status_inputs.unanswered(job, evs) == 1
    assert [event["kind"] for _, event in acknowledgements.pending(job)] == ["question"]

    path = job / "state.json"
    core.runner_started(core.load_state(job), path)
    cache.read(job, [])
    assert status_inputs.pending_input_ids([raw for raw, _ in cache.rows]) == set()
    assert acknowledgements.pending(job) == []


def test_cancelled_and_expired_requests_cannot_be_answered(job):
    inputs = worker_input.Requests(job)
    replies = []
    for native_id, timeout in ((7, 0), (8, 60)):
        inputs.add(native_id, "permission", {}, ["once", "reject"],
                   lambda action, value: replies.append(action), timeout=timeout)
    expired, cancelled = inputs.read()
    inputs.cancel(8)
    for identifier in (expired, cancelled):
        with pytest.raises(ValueError, match="no longer pending"):
            worker_input.control(job, identifier, "once", None)
    inputs.poll()
    assert replies == ["timeout"]


@pytest.mark.parametrize("tool,deny,kind,expected", [
    ("read", [], "allow_once", "native-choice"),
    ("edit", [], "allow_once", None),
    ("read", ["read_file(/private)"], "allow_once", None),
    ("read", [], "allow_always", None),
])
def test_agy_only_offers_safe_one_time_approval(tool, deny, kind, expected):
    assert agy_acp.read_approval({"deny": deny}, {
        "toolCall": {"kind": tool}, "options": [{"kind": kind, "optionId": "native-choice"}],
    }) == expected


def test_agy_never_treats_a_command_subject_as_a_read():
    params = {"toolCall": {"kind": "read"}, "options": [{"kind": "allow_once", "optionId": "yes"}]}
    assert agy_acp.read_approval({}, {**params, "subject": {"type": "command"}}) is None
    assert agy_acp.read_approval({}, {**params, "toolCall": {"kind": "read", "name": "run_command"}}) is None


@pytest.mark.parametrize("id_only", [True, False])
def test_agy_replies_to_the_native_request_on_the_same_connection(job, monkeypatch, id_only):
    state = {"backend": "agy", "sandbox": "workspace-write", "cwd": str(job)}
    path = job / "state.json"
    core.save(path, state)
    calls = []

    class Rpc:
        def __init__(self, *_):
            self.events = deque()
            self.seq = 0
            self.replied = False

        def call(self, method, params):
            if method == "initialize":
                assert params["clientCapabilities"]["elicitation"] == {"form": {}}
                return {"protocolVersion": 1}
            assert method == "session/new"
            return {"sessionId": "agy-session"}

        def send(self, message):
            calls.append(message)
            if message.get("method") == "session/prompt":
                tool = {"toolCallId": "fixture", "kind": "read", "title": "Read a fixture",
                        "rawInput": {"Path": "fixture"}}
                if id_only:
                    self.events.append({"method": "session/update", "params": {"sessionId": "agy-session",
                                        "update": {"sessionUpdate": "tool_call", **tool}}})
                    tool = {"toolCallId": "fixture"}
                self.events.append({"id": 9, "method": "session/request_permission", "params": {
                    "sessionId": "agy-session", "options": [
                        {"kind": "allow_once", "optionId": "native-choice"},
                        {"kind": "reject_once", "optionId": "deny"},
                    ], "toolCall": tool,
                }})
            elif message.get("id") == 9:
                self.replied = True
                self.events.append({"id": "prompt-1", "result": {"stopReason": "end_turn"}})

        def read(self, _):
            assert not self.replied
            pending = json.loads((job / worker_input.FILE).read_text())["pending"]
            assert next(iter(pending.values()))["request"]["rawInput"] == {"Path": "fixture"}
            worker_input.control(job, next(iter(pending)), "once", None)
            return None

        def close(self):
            pass

    monkeypatch.setattr(agy_acp, "Rpc", Rpc)
    monkeypatch.setattr(agy_acp.agy, "build_home", lambda *_: None)
    monkeypatch.setattr(agy_acp.agy, "burn_check", lambda *_: None)
    monkeypatch.setattr(agy_acp.quota_pressure, "sample_agy", lambda *_: None)
    agy_acp.run(job, state, path, "Read a fixture")
    assert len(calls) == 2
    assert calls[1] == {"id": 9, "result": {"outcome": {
        "outcome": "selected", "optionId": "native-choice",
    }}}
