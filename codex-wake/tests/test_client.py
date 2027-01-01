import json
from pathlib import Path

import pytest

from codex_wake import client


@pytest.fixture
def transport(monkeypatch):
    sockets, peers = [], []
    responses = {
        "initialize": {},
        "mcpServerStatus/list": {
            "data": [{"name": "codex_tui", "tools": {"send_message_to_thread": {}}}],
            "nextCursor": None,
        },
        "mcpServer/tool/call": {
            "content": [{"type": "text", "text": '{"threadId":"target-thread"}'}],
        },
        "thread/read": {"thread": {"id": "target-thread", "status": {"type": "idle"}}},
    }

    class Socket:
        closed = False

        def __init__(self, *args):
            sockets.append(self)

        def settimeout(self, timeout):
            pass

        def connect(self, path):
            self.path = path

        def close(self):
            self.closed = True

    class Peer:
        closed = False

        def __init__(self, *args, **kwargs):
            self.requests = []
            peers.append(self)

        def settimeout(self, timeout):
            pass

        def send(self, payload):
            self.requests.append(json.loads(payload))

        def recv(self):
            if responses.get("_frames"):
                return json.dumps(responses["_frames"].pop(0))
            request = self.requests[-1]
            result = responses[request["method"]]
            if isinstance(result, list):
                result = result.pop(0)
            if isinstance(result, Exception):
                raise result
            return json.dumps({"id": request["id"], "result": result})

        def close(self):
            self.closed = True

    monkeypatch.setattr(client.socket, "socket", Socket)
    monkeypatch.setattr(client, "create_connection", Peer)
    return sockets, peers, responses


def test_bridge_worker_cannot_target_even_an_explicit_root_home(transport, monkeypatch):
    monkeypatch.setenv("AGENT_BRIDGE_WORKER", "1")
    with pytest.raises(RuntimeError, match="Bridge owns wake delivery"):
        client.Wake("target-thread", "/root-home").send("do not send")
    assert not transport[0]


def test_target_is_frozen_and_every_call_closes_connection(transport, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", "/target-home")
    wake = client.Wake("target-thread")
    monkeypatch.setenv("CODEX_HOME", "/another-home")
    wake.check()
    wake.send("first event")
    wake.send("second event")
    sockets, peers, _ = transport
    assert len(peers) == 3
    assert all(socket.closed and socket.path.startswith("/target-home/") for socket in sockets)
    assert all(peer.closed for peer in peers)
    for peer in peers[1:]:
        args = peer.requests[-1]["params"]
        assert args["threadId"] == args["arguments"]["threadId"] == "target-thread"


def test_preflight_uses_read_only_status_api_and_all_pages(transport):
    transport[2]["mcpServerStatus/list"] = [
        {"data": [], "nextCursor": "page2"},
        {"data": [{"name": "codex_tui", "tools": {"send_message_to_thread": {}}}], "nextCursor": None},
    ]
    client.Wake("target-thread").check()
    requests = transport[1][0].requests
    assert [
        request["params"]["cursor"] for request in requests if request["method"] == "mcpServerStatus/list"
    ] == [None, "page2"]
    assert all(request["method"] != "mcpServer/tool/call" for request in requests)


def test_raw_notifications_and_nonmatching_ids_cannot_answer_a_request(transport):
    transport[2]["_frames"] = [
        {"method": "turn/completed", "params": {"turn": {"status": "completed"}}},
        {"id": 1, "method": "server/request", "params": {}},
        {"id": True, "error": {"code": -1, "message": "not an integer request id"}},
        {"id": "1", "error": {"code": -1, "message": "not the same request id"}},
        {"id": 99, "result": {"unrelated": True}},
    ]
    client.Wake("target-thread").check()
    assert not transport[2]["_frames"]
    assert [request["method"] for request in transport[1][0].requests] == [
        "initialize", "initialized", "mcpServerStatus/list",
    ]


@pytest.mark.parametrize(
    "pages",
    [
        [{"data": []}],
        [{"data": [], "nextCursor": False}],
        [{"data": [], "nextCursor": "x"}, {"data": [], "nextCursor": "x"}],
    ],
)
def test_invalid_pagination_fails_and_closes(transport, pages):
    transport[2]["mcpServerStatus/list"] = pages
    with pytest.raises(RuntimeError, match="Invalid Codex MCP server list"):
        client.Wake("target-thread").check()
    assert transport[0][0].closed and transport[1][0].closed


@pytest.mark.parametrize(
    "result",
    [
        {"isError": True, "content": []},
        {"isError": 0, "content": []},
        {},
        {"content": [{"type": "text", "text": "not-json"}]},
        {"content": [{"type": "text", "text": '{"threadId":"wrong-thread"}'}]},
    ],
)
def test_rejected_or_misdirected_send_never_retries(transport, result):
    transport[2]["mcpServer/tool/call"] = result
    with pytest.raises(RuntimeError):
        client.Wake("target-thread").send("event")
    assert len(transport[1]) == 1
    assert transport[0][0].closed and transport[1][0].closed


@pytest.mark.parametrize("status_available", [True, False])
def test_rejection_reports_native_reason_and_checks_only_the_recipient(transport, status_available):
    responses = transport[2]
    responses["mcpServer/tool/call"] = {"isError": True, "content": [{
        "type": "text", "text": "Cannot resume this task\nbecause its history is unavailable. " + "x" * 1000,
    }]}
    if not status_available:
        responses["thread/read"] = OSError("private transport detail")
    with pytest.raises(client.MessageRejected, match="did not queue a retry") as error:
        client.Wake("sender-thread").send("event", recipient="target-thread")
    message = str(error.value)
    assert "Cannot resume this task because its history is unavailable" in message
    assert "\n" not in message and len(message) < 500
    assert f"Recipient status: {'idle' if status_available else 'unavailable'}" in message
    assert "private transport detail" not in message
    requests = transport[1][0].requests
    assert [request["method"] for request in requests[-2:]] == ["mcpServer/tool/call", "thread/read"]
    assert requests[-1]["params"] == {"threadId": "target-thread", "includeTurns": False}


def test_rejected_preflight_explains_fresh_tabs_without_sending(transport):
    transport[2]["_frames"] = [{"id": 1, "result": {}}, {"id": 2, "error": {"code": -32600}}]
    with pytest.raises(RuntimeError, match="-32600.*first turn"):
        client.Wake("target-thread").check()
    methods = [r["method"] for r in transport[1][0].requests]
    assert methods == ["initialize", "initialized", "mcpServerStatus/list"]


def test_unavailable_capability_does_not_send(transport):
    transport[2]["mcpServerStatus/list"] = {"data": [], "nextCursor": None}
    with pytest.raises(RuntimeError, match="requires codex_tui"):
        client.Wake("target-thread").check()


def test_transport_failure_is_bounded_and_does_not_echo_server_data(transport):
    transport[2]["mcpServer/tool/call"] = OSError("private response")
    with pytest.raises(RuntimeError, match="failed \\(OSError\\)") as error:
        client.Wake("target-thread").send("event")
    assert "private response" not in str(error.value)
    assert "Delivery is unconfirmed" in str(error.value)
    assert transport[0][0].closed and transport[1][0].closed


def test_sandbox_permission_failure_names_the_delivery_context_not_the_transport(transport):
    transport[2]["mcpServerStatus/list"] = PermissionError("socket denied")
    with pytest.raises(RuntimeError, match="host hook") as error:
        client.Wake("target-thread").check()
    assert "socket denied" not in str(error.value)
    assert "never escalate codex-wake run" in str(error.value)


@pytest.mark.parametrize("thread", [None, "", "a\nb", "x" * 201, 1])
def test_invalid_target_never_opens_connection(transport, thread):
    with pytest.raises(RuntimeError, match="target thread"):
        client.Wake(thread)
    assert not transport[0]


def test_message_limit_is_utf8_bytes_and_checked_before_connecting(transport):
    client.validate_message("é" * 500)
    with pytest.raises(RuntimeError, match="task-message limit"):
        client.Wake("target-thread").send("é" * 501)
    assert not transport[0]


def test_explicit_home_wins_over_environment(monkeypatch):
    monkeypatch.setenv("CODEX_HOME", "/another-home")
    assert client.Wake("target-thread", "/explicit-home").home == Path("/explicit-home")


def test_peer_message_preserves_sender_context_and_validates_recipient_receipt(transport):
    client.Wake("sender-thread").send("peer message", recipient="target-thread")
    args = transport[1][0].requests[-1]["params"]
    assert args["threadId"] == "sender-thread"
    assert args["arguments"]["threadId"] == "target-thread"
    assert "model" not in args["arguments"]


def test_misdirected_peer_receipt_never_retries(transport):
    with pytest.raises(RuntimeError, match="different thread"):
        client.Wake("sender-thread").send("peer message", recipient="another-target")
    assert len(transport[1]) == 1
