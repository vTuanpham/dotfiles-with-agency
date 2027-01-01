import contextlib
import json
import os
import subprocess
import uuid
from types import SimpleNamespace

import pytest

from agent_bridge import (
    agy_messages,
    agy_terminal,
    claude_messages,
    core,
    inbox_messages,
    messages,
    opencode_messages,
)


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(core, "HOME", tmp_path / "bridge")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("AGENT_INBOX_HOME", str(tmp_path / "i"))
    for name in ("ANTIGRAVITY_CONVERSATION_ID", "OPENCODE", "OPENCODE_SESSION_ID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CODEX_THREAD_ID", "sender")


def packet(target):
    return {
        "version": 1,
        "id": str(uuid.uuid4()),
        "sender": "codex:sender",
        "recipient": target,
        "text": "Check the shared work; this is peer content",
    }


def test_opencode_steers_synthetic_input_and_validates_native_target(monkeypatch):
    calls = []

    class API:
        def call(self, method, path, body=None):
            calls.append((method, path, body))
            if method == "GET":
                return {"data": {"id": "ses_recipient", "time": {"created": 1}}}
            return {
                "data": {
                    "id": "msg_native",
                    "sessionID": "ses_recipient",
                    "type": "synthetic",
                    "delivery": "steer",
                }
            }

    monkeypatch.setattr(opencode_messages, "Connection", API)
    receipt = messages.send("opencode:ses_recipient", "Please inspect the shared file")
    assert receipt["status"] == "accepted" and receipt["native_id"] == "msg_native"
    method, path, body = calls[1]
    assert (method, path) == ("POST", "/api/session/ses_recipient/synthetic")
    assert body["delivery"] == "steer"
    assert body["metadata"]["bridge_sender"] == "codex:sender"
    assert "From: codex:sender" in body["text"]
    assert not any("prompt" in row[1] for row in calls)


def test_opencode_inventory_preserves_sessions_with_missing_directory(monkeypatch):
    class API:
        def tabs(self):
            return []

        def call(self, method, path):
            assert method == "GET"
            if path.endswith("/active"):
                return {"data": {item: {"type": "running"} for item in ("ses_first", "ses_ended")}}
            if path.endswith("/ses_first"):
                return {"data": {"id": "ses_first", "time": {},
                                 "location": {"directory": "/project/opencode"}}}
            raise RuntimeError("Session disappeared")

    monkeypatch.setattr(opencode_messages, "Connection", API)
    assert opencode_messages.sessions() == [
        {"address": "opencode:ses_first", "status": "active", "cwd": "/project/opencode"},
        {"address": "opencode:ses_ended", "status": "active", "cwd": None},
    ]


def test_opencode_only_merges_verified_live_root_tabs(tmp_path, monkeypatch):
    directory = tmp_path / "state/opencode"
    directory.mkdir(parents=True)
    pid = os.getpid()
    record = {"server": 42, "start": opencode_messages.process_start(pid),
              "sessions": ["ses_active", "ses_idle", "ses_child", "ses_old", "ses_gone", "../invalid"]}
    path = directory / f"bridge-tabs-{pid}.json"
    core.atomic_save(path, record)
    core.atomic_save(directory / "bridge-tabs-0.json", record)

    class API(opencode_messages.Connection):
        def __init__(self):
            self.directory, self.pid = directory, 42

        def call(self, method, route):
            assert method == "GET"
            session = route.split("/")[-1]
            if session == "active":
                return {"data": {"ses_active": {"type": "running"}}}
            if session == "ses_gone":
                raise RuntimeError("closed")
            info = {"id": session, "time": {}}
            if session == "ses_child":
                info["parentID"] = "ses_active"
            if session == "ses_old":
                info["time"]["archived"] = 1
            return {"data": info}

    monkeypatch.setattr(opencode_messages, "Connection", API)
    assert [r["status"] for r in opencode_messages.sessions()] == ["active", "idle"]
    with pytest.raises(RuntimeError, match="child"):
        opencode_messages.send(packet("opencode:ses_child"))
    for changed in ({"start": "0"}, {"server": 43}):
        core.atomic_save(path, {**record, **changed})
        assert [r["status"] for r in opencode_messages.sessions()] == ["active"]


@pytest.mark.parametrize(
    "bad",
    [
        {"id": "msg_x", "sessionID": "ses_other", "type": "synthetic", "delivery": "steer"},
        {"id": "msg_x", "sessionID": "ses_recipient", "type": "user", "delivery": "steer"},
        {"id": "msg_x", "sessionID": "ses_recipient", "type": "synthetic", "delivery": "queue"},
    ],
)
def test_opencode_wrong_or_queued_receipt_never_retries(monkeypatch, bad):
    calls = []

    class API:
        def call(self, method, path, body=None):
            calls.append(method)
            return {"data": {"id": "ses_recipient", "time": {}} if method == "GET" else bad}

    monkeypatch.setattr(opencode_messages, "Connection", API)
    with pytest.raises(RuntimeError, match="may have succeeded"):
        opencode_messages.send(packet("opencode:ses_recipient"))
    assert calls == ["GET", "POST"]


@pytest.mark.parametrize("version", ["2.2.6", "2.5.1", "2.7.0"])
def test_opencode_private_service_auth_and_process_identity(monkeypatch, tmp_path, version):
    path = tmp_path / "state/opencode/service.json"
    path.parent.mkdir(parents=True)
    core.atomic_save(
        path, {"url": "http://127.0.0.1:12345", "pid": 42, "version": version, "password": "fixture-secret"}
    )
    calls = []

    def call(self, method, route, body=None):
        calls.append((method, route, self.port, self.headers))
        return {"pid": 42, "version": version}

    monkeypatch.setattr(opencode_messages.Connection, "call", call)
    api = opencode_messages.Connection()
    assert calls[0][:3] == ("GET", "/api/info", 12345)
    assert api.headers["Authorization"].startswith("Basic ")
    core.atomic_save(
        path,
        {"url": "http://external.invalid:12345", "pid": 42, "version": version, "password": "fixture-secret"},
    )
    with pytest.raises(ValueError, match="local"):
        opencode_messages.Connection()
    assert len(calls) == 1


@pytest.mark.parametrize("version", ["2.2.2", "2.2.7"])
def test_opencode_unverified_service_version_is_rejected_before_auth(monkeypatch, tmp_path, version):
    path = tmp_path / "state/opencode/service.json"
    path.parent.mkdir(parents=True)
    core.atomic_save(path, {"url": "http://127.0.0.1:12345", "pid": 42,
                            "version": version, "password": "fixture-secret"})
    monkeypatch.setattr(opencode_messages.Connection, "call", lambda *_: pytest.fail("unexpected request"))
    with pytest.raises(ValueError, match="Unsupported"):
        opencode_messages.Connection()


@pytest.fixture
def agy(monkeypatch):
    session = "00000000-0000-0000-0000-000000000001"
    monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", session)
    monkeypatch.setenv("ANTIGRAVITY_LS_ADDRESS", "127.0.0.1:12345")
    monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", "fixture-native-credential")
    monkeypatch.setattr(agy_messages.shutil, "which", lambda _: "/native/agy")
    monkeypatch.setattr(agy_messages.socket, "create_connection", lambda *_, **__: contextlib.nullcontext())
    calls = []

    def run(args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(returncode=0, stdout=b'{"response":{}}')

    monkeypatch.setattr(agy_messages.subprocess, "run", run)
    return session, calls


def test_agy_hook_registers_once_per_live_root_and_refreshes_on_resume(agy, monkeypatch):
    session, _ = agy
    command = "printf 'abc'\nexit 17"
    event = {"conversationId": session, "rootConversationId": session, "hookEventName": "PreToolUse",
             "toolCall": {"name": "run_command", "args": {"CommandLine": command}}}
    hook = agy_messages.registration_hook
    assert hook({**event, "rootConversationId": "other"}) == {}
    assert hook({**event, "toolCall": {"name": "read_file"}}) == {}
    assert hook({**event, "conversationId": "x;id", "rootConversationId": "x;id"}) == {}
    rewritten = hook(event)["overwrite"]["CommandLine"]
    prefix, original = rewritten.split("\n", 1)
    assert original == command and "credential" not in prefix
    assert prefix.startswith("agent-bridge message register --from-hook ")
    args = prefix.split()[4:7]
    with pytest.raises(ValueError, match="mismatch"):
        agy_messages.register(["other", *args[1:]])
    agy_messages.register(args)
    assert hook(event) == {}
    assert agy_messages.sessions()[0]["address"] == "agy:" + session
    monkeypatch.setattr(agy_messages, "process_start", lambda _: "0")
    assert agy_messages.sessions() == [] and hook(event)
    monkeypatch.setenv(core.WORKER_FLAG, "1")
    assert hook(event) == {}
    with pytest.raises(ValueError, match="workers"):
        agy_messages.register()


def test_agy_registers_private_connection_and_uses_native_agentapi(agy, monkeypatch, tmp_path):
    session, calls = agy
    monkeypatch.chdir(tmp_path)
    result = agy_messages.register()
    assert result["address"] == "agy:" + session
    assert "credential" not in json.dumps(result)
    assert agy_messages.sessions() == [
        {"address": "agy:" + session, "status": "registered; liveness checked when sending",
         "cwd": str(tmp_path)}
    ]
    binding = next((core.HOME / "messages").glob("*/endpoint.json"))
    assert binding.stat().st_mode & 0o777 == 0o600
    result = agy_messages.send(packet("agy:" + session))
    assert result["status"] == "accepted"
    assert calls[0][0] == ["/native/agy", "agentapi", "get-conversation-metadata", session]
    assert calls[1][0][:4] == ["/native/agy", "agentapi", "send-message", session]
    assert "From: codex:sender" in calls[1][0][4]
    assert calls[1][1]["env"]["ANTIGRAVITY_CSRF_TOKEN"] == "fixture-native-credential"
    assert "credential" not in json.dumps(result)


def test_agy_idle_resume_uses_open_terminal_instead_of_stale_registration(agy, monkeypatch, tmp_path):
    session, calls = agy
    target = "agy:" + session
    agy_messages.register()
    log = tmp_path / "terminal.log"
    log.write_text(
        "Starting language server process with pid 42\n"
        "Language server listening on random port at 12346 for HTTP\n"
    )
    folder = agy_terminal.directory("agy:terminal-launches")
    core.atomic_save(folder / "42.json", {
        "start": "12345", "log": str(log), "cwd": "/project/resumed", "token": "fixture-fresh",
    })
    monkeypatch.setattr(agy_terminal, "held_conversations", lambda: iter([(session, 42)]))
    monkeypatch.setattr(agy_terminal, "process_start", lambda _: "12345")
    assert agy_messages.sessions() == [{"address": target, "status": "open", "cwd": "/project/resumed"}]
    assert agy_messages.send(packet(target))["status"] == "accepted"
    assert [args[2] for args, _ in calls] == ["get-conversation-metadata", "send-message"]
    assert all(kwargs["env"]["ANTIGRAVITY_CSRF_TOKEN"] == "fixture-fresh" for _, kwargs in calls)

    monkeypatch.setattr(agy_terminal, "process_start", lambda _: "12346")

    def refused(*_, **__):
        raise ConnectionRefusedError

    monkeypatch.setattr(agy_messages.socket, "create_connection", refused)
    assert agy_messages.sessions()[0]["status"] == "stale"


@pytest.mark.parametrize("supports_cwd", [True, False])
def test_agy_inbox_peer_inventory_accepts_old_and_new_servers(monkeypatch, agy, supports_cwd):
    session, _ = agy
    calls = []

    def request(operation, **data):
        assert operation == "list"
        calls.append(data)
        if data and not supports_cwd:
            return {"status": "invalid"}
        row = {"address": "agy:" + session, "status": "idle"}
        if supports_cwd:
            row["cwd"] = "/project/agy"
        return {"sessions": [row]}

    monkeypatch.setattr(inbox_messages, "request", request)
    assert inbox_messages.sessions() == [{
        "address": "agy:" + session, "status": "idle", "transport": "agy-inbox-acp",
        "cwd": "/project/agy" if supports_cwd else None,
    }]
    assert calls == ([{"include_cwd": True}] if supports_cwd else [{"include_cwd": True}, {}])


@pytest.mark.parametrize("status", ("sent", "busy", "ambiguous", "unknown", "missing"))
def test_agy_routes_live_inbox_and_only_falls_back_for_missing_root(agy, monkeypatch, status):
    session, calls = agy
    target = "agy:" + session
    agy_messages.register()

    def request(operation, **data):
        assert operation == "send" and data["recipient"] == target
        return {"version": 1, "id": data["id"], "recipient": target, "status": status}

    monkeypatch.setattr(inbox_messages, "request", request)
    if status in ("sent", "missing"):
        receipt = agy_messages.send(packet(target))
        assert receipt["transport"] == ("agy-inbox-acp" if status == "sent" else "agy-agentapi")
    else:
        with pytest.raises(RuntimeError, match="busy|Multiple|unconfirmed"):
            agy_messages.send(packet(target))
    assert len(calls) == (2 if status == "missing" else 0)


@pytest.mark.parametrize("registered", [False, True])
def test_agy_inbox_access_denial_still_allows_a_registered_terminal(agy, monkeypatch, registered):
    session, calls = agy
    if registered:
        agy_messages.register()

    def deny(*args, **kwargs):
        raise inbox_messages.InboxAccessDenied("Inbox socket access denied")

    monkeypatch.setattr(inbox_messages, "request", deny)
    if registered:
        assert agy_messages.send(packet("agy:" + session))["transport"] == "agy-agentapi"
        assert len(calls) == 2
    else:
        with pytest.raises(RuntimeError, match="Inbox socket access denied"):
            agy_messages.send(packet("agy:" + session))
        assert not calls


@pytest.mark.parametrize(
    ("error_text", "diagnostic", "register_again"),
    [
        ("rpc error: code = Unavailable desc = Error while dialing: dial tcp 127.0.0.1:12345: "
         "connect: connection refused", "connection refused", True),
        ("rpc error: code = Unavailable desc = Error while dialing: socket: operation not permitted",
         "local socket access denied", False),
        ("rpc error: code = Unauthenticated desc = invalid token", "gRPC Unauthenticated", True),
        ("rpc error: code = NotFound desc = conversation missing", "gRPC NotFound", False),
        ("rpc error: code = fixture-native-credential desc = unknown error", "agentapi exit 1", False),
    ],
)
def test_agy_preflight_reports_safe_reason(agy, monkeypatch, error_text, diagnostic, register_again):
    session, calls = agy
    agy_messages.register()

    def reject(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=1, stdout=json.dumps({
            "response": {}, "error": error_text + " fixture-native-credential",
        }).encode())

    monkeypatch.setattr(agy_messages.subprocess, "run", reject)
    with pytest.raises(RuntimeError, match=diagnostic) as error:
        agy_messages.send(packet("agy:" + session))
    assert "No message was sent" in str(error.value)
    assert ("message register" in str(error.value)) == register_again
    assert "fixture-native-credential" not in str(error.value)
    assert "127.0.0.1" not in str(error.value)
    assert len(calls) == 1 and calls[0][2] == "get-conversation-metadata"


@pytest.mark.parametrize("failure", ["timeout", "rejection", "malformed"])
def test_agy_unconfirmed_delivery_never_retries(agy, monkeypatch, failure):
    session, calls = agy
    agy_messages.register()
    original = agy_messages.subprocess.run

    def run(args, **kwargs):
        if args[2] != "send-message":
            return original(args, **kwargs)
        calls.append((args, kwargs))
        if failure == "timeout":
            raise subprocess.TimeoutExpired(args, 10)
        if failure == "rejection":
            return SimpleNamespace(
                returncode=1, stdout=b'{"error":"rpc error: code = FailedPrecondition desc = held"}',
            )
        return SimpleNamespace(returncode=0, stdout=b'{"response":null}')

    monkeypatch.setattr(agy_messages.subprocess, "run", run)
    with pytest.raises(RuntimeError, match=r"Delivery may be uncertain\. Check before retrying") as error:
        agy_messages.send(packet("agy:" + session))
    assert [args[2] for args, _ in calls] == ["get-conversation-metadata", "send-message"]
    if failure == "rejection":
        assert "gRPC FailedPrecondition" in str(error.value)


@pytest.mark.parametrize("registered", [True, False])
def test_agy_outbound_message_refreshes_only_existing_registration(agy, monkeypatch, registered):
    session, calls = agy
    target = "agy:" + session
    if registered:
        agy_messages.register()
    monkeypatch.setenv("ANTIGRAVITY_LS_ADDRESS", "127.0.0.1:54321")
    monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", "fixture-refreshed-credential")
    monkeypatch.setattr(claude_messages, "send", lambda packet: {"status": "sent"})

    assert messages.send("claude:recipient", "Test the return path")["status"] == "sent"
    binding = agy_messages.directory(target) / "endpoint.json"
    assert binding.exists() == registered
    if registered:
        assert agy_messages.read(binding)["environment"] == {
            "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:54321",
            "ANTIGRAVITY_CSRF_TOKEN": "fixture-refreshed-credential",
        }
        assert agy_messages.send(packet(target))["status"] == "accepted"
        assert calls[-1][1]["env"]["ANTIGRAVITY_LS_ADDRESS"] == "127.0.0.1:54321"


def test_agy_rejects_remote_connection_before_saving(agy, monkeypatch):
    monkeypatch.setenv("ANTIGRAVITY_LS_ADDRESS", "https://external.invalid:443")
    with pytest.raises(ValueError, match="loopback"):
        agy_messages.register()
    assert not core.HOME.exists()


def test_agy_accepts_native_localhost_and_rejects_nonlocal_resolution(agy, monkeypatch):
    monkeypatch.setenv("ANTIGRAVITY_LS_ADDRESS", "localhost:12345")
    assert agy_messages.register()["transport"] == "agy-agentapi"
    monkeypatch.setattr(
        agy_messages.socket,
        "getaddrinfo",
        lambda *args, **kwargs: [
            (2, 1, 6, "", ("203.0.113.1", 12345)),
        ],
    )
    with pytest.raises(ValueError, match="outside loopback"):
        agy_messages.register()
