import io
import json
import sys
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from agent_bridge import acknowledgements, core, opencode_input, opencode_supervisor
from agent_bridge.status_inputs import unanswered


def test_native_client_exposes_provider_form_and_permission_without_answering(monkeypatch, capsys):
    request = {"id": "per_test", "action": "websearch", "resources": ["documentation"],
               "sessionID": "ses_worker", "save": ["*"]}
    form = {"id": "frm_test", "sessionID": "ses_worker", "title": "Web Search", "fields": []}
    calls = []

    def rpc(url, password, method, path, body=None, **kwargs):
        calls.append((method, path, body))
        if path == "/api/session":
            return {"id": "ses_worker"}
        if path.endswith("/prompt"):
            return {"id": body["id"], "sessionID": "ses_worker", "time": {"created": 100}}
        if path.startswith("/api/experimental/job?"):
            return []
        if path == "/api/session/active":
            return {}

    def stream():
        yield {"type": "server.connected"}
        yield {"type": "session.inbox.delivered", "data": {
            "sessionID": "ses_worker", "inboxID": calls[-1][2]["id"],
        }}
        yield {"type": "permission.asked", "data": request}
        yield {"type": "permission.replied", "data": {"requestID": request["id"]}}
        yield {"type": "form.created", "data": {"form": form}}
        yield {"type": "form.replied", "data": {"id": form["id"]}}
        yield {"type": "session.execution.succeeded", "data": {"sessionID": "ses_worker"}}

    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps("Search the docs") + "\n"))
    monkeypatch.setenv("OPENCODE_PASSWORD", "disposable-fixture")
    monkeypatch.setattr(opencode_supervisor, "native_request", rpc)
    monkeypatch.setattr(opencode_supervisor, "events", lambda *_: nullcontext(stream()))
    args = SimpleNamespace(session=None, title="Fixture", model="p/m#high")
    assert opencode_supervisor.turn("local", args) == 0
    assert calls[1] == ("POST", "/api/session/ses_worker/model",
                        {"model": {"providerID": "p", "id": "m", "variant": "high"}})
    assert [method for method, _, _ in calls].count("POST") == 3
    output = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert output[1]["type"] == "prompt_accepted"
    assert output[2:6] == [{"bridge_input": {"kind": "permission", "request": request}},
                           {"bridge_input_closed": request["id"]},
                           {"bridge_input": {"kind": "form", "request": form}},
                           {"bridge_input_closed": form["id"]}]
    assert output[-1]["type"] == "session_completed"


@pytest.mark.parametrize("kind,decision,answer,method,body", [
    ("permission", "always", None, "POST", {"decision": "always"}),
    ("permission", "reject", None, "POST", {"decision": "reject"}),
    ("form", None, '{"choice":"allow"}', "POST", {"answer": {"choice": "allow"}}),
    ("form", "reject", None, "DELETE", None),
])
def test_owner_reply_resolves_exact_request(tmp_path, monkeypatch, kind, decision, answer, method, body):
    job = tmp_path / "owner/job"
    job.mkdir(parents=True)
    core.save(job / "state.json", {"backend": "opencode", "runnerPid": 9})
    monkeypatch.setattr(opencode_input, "running", lambda state: True)
    connection = {"url": "local", "password": "fixture", "pid": 9}
    pending = {}
    request = {"id": "fixture_id", "sessionID": "ses_worker", "action": "websearch",
               "resources": ["docs"], "title": "Web Search", "save": ["*"]}
    opencode_input.publish(job, connection, pending, {"bridge_input": {"kind": kind, "request": request}}, {})
    assert (job / opencode_input.FILE).stat().st_mode & 0o777 == 0o600
    assert acknowledgements.pending(job)[0][1]["inputId"] == "fixture_id"
    assert unanswered(job, [item for _, item in acknowledgements.event_lines(job)]) == 1
    calls = []

    def rpc(url, password, method, path, body=None):
        calls.append((method, path, body))
        return request if method == "GET" else None

    monkeypatch.setattr(opencode_input, "native_request", rpc)
    opencode_input.control(job, "fixture_id", decision, answer)
    path = f"/api/session/ses_worker/{kind}/fixture_id"
    assert calls == [("GET", path, None), (method, path + ("/reply" if method == "POST" else ""), body)]
    opencode_input.publish(job, connection, pending, {"bridge_input_closed": "fixture_id"}, {})
    assert acknowledgements.pending(job) == []
    assert unanswered(job, [item for _, item in acknowledgements.event_lines(job)]) == 0


@pytest.mark.parametrize("sandbox,allow,deny,field,key,auto_reply", [
    ("workspace-write", ["websearch"], [], "choice", "websearch.provider", True),
    ("workspace-write", ["websearch(*)"], [], "choice", "websearch.provider", True),
    ("workspace-write", ["websearch(docs *)"], [], "choice", "websearch.provider", False),
    ("workspace-write", ["webfetch"], [], "choice", "websearch.provider", False),
    ("workspace-write", ["websearch"], ["websearch"], "choice", "websearch.provider", False),
    ("read-only", ["websearch"], [], "choice", "websearch.provider", False),
    ("workspace-write", ["websearch"], [], "provider", "websearch.provider", False),
    ("workspace-write", ["websearch"], [], "choice", "other", False),
])
def test_only_full_launch_grant_can_answer_first_use_form(tmp_path, monkeypatch, sandbox, allow, deny,
                                                       field, key, auto_reply):
    job = tmp_path / "owner/job"
    job.mkdir(parents=True)
    requests = []
    monkeypatch.setattr(opencode_input, "native_request", lambda *args: requests.append(args))
    form = {"id": "frm_test", "sessionID": "ses_worker", "title": "Fixture", "metadata": {"kind": key},
            "fields": [{"key": field, "type": "string", "options": [
                {"value": value} for value in ("allow", "choose", "disable")
            ]}]}
    pending = {}
    connection = {"url": "local", "password": "fixture", "pid": 9}
    opencode_input.publish(job, connection, pending, {"bridge_input": {"kind": "form", "request": form}},
                           {"sandbox": sandbox, "allow": allow, "deny": deny})
    if auto_reply:
        assert requests == [("local", "fixture", "POST", "/api/session/ses_worker/form/frm_test/reply",
                             {"answer": {"choice": "allow"}})]
        assert not pending
    else:
        assert not requests
        assert list(pending) == ["frm_test"]
