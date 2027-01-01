"""Deliver through the current Codex app server's native task-message tool."""

import json
import os
import socket
import time
from contextlib import contextmanager
from pathlib import Path

from websocket import WebSocketException, create_connection

TIMEOUT = 15
MAX_RESPONSE = 8 * 1024 * 1024
MAX_MESSAGE = 1000


class MessageRejected(RuntimeError):
    """The native tool explicitly returned an error for the send."""


def validate_message(prompt):
    if not isinstance(prompt, str) or not prompt.strip():
        raise RuntimeError("Codex task notification must be nonempty text")
    if len(prompt.encode("utf-8")) > MAX_MESSAGE:
        raise RuntimeError("Notification exceeds Codex native task-message limit (1000 UTF-8 bytes)")


@contextmanager
def connection(home):
    transport = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    transport.settimeout(TIMEOUT)
    websocket = None
    sequence = 0

    def call(method, params):
        nonlocal sequence
        sequence += 1
        websocket.send(json.dumps({"id": sequence, "method": method, "params": params}))
        deadline = time.monotonic() + TIMEOUT
        while time.monotonic() < deadline:
            websocket.settimeout(max(0.1, deadline - time.monotonic()))
            payload = websocket.recv()
            if not isinstance(payload, str) or len(payload.encode("utf-8")) > MAX_RESPONSE:
                raise RuntimeError("Invalid Codex wake delivery response")
            response = json.loads(payload)
            if not isinstance(response, dict):
                raise RuntimeError("Invalid Codex wake delivery response")
            if type(response.get("id")) is not int or response["id"] != sequence or "method" in response:
                continue
            if "error" in response:
                error = response["error"]
                code = error.get("code") if isinstance(error, dict) else None
                suffix = f" (RPC code {code})" if type(code) is int else ""
                if code == -32600 and method == "mcpServerStatus/list":
                    suffix += ". Check the task MCP and saved history. A fresh tab needs a first turn."
                raise RuntimeError(f"Codex wake delivery rejected {method}{suffix}")
            result = response.get("result")
            if not isinstance(result, dict):
                raise RuntimeError("Invalid Codex wake delivery result")
            return result
        raise RuntimeError(f"Codex wake delivery timed out: {method}")

    try:
        transport.connect(str(home / "app-server-control/app-server-control.sock"))
        websocket = create_connection(
            "ws://localhost/",
            socket=transport,
            timeout=TIMEOUT,
            suppress_origin=True,
        )
        call(
            "initialize",
            {
                "clientInfo": {"name": "codex_wake", "version": "0.1.0"},
                "capabilities": {"experimentalApi": True},
            },
        )
        websocket.send(json.dumps({"method": "initialized"}))
        yield call
    except PermissionError:
        raise RuntimeError(
            "Codex control socket is not reachable from here (PermissionError): a sandboxed command "
            "cannot deliver. Use the installed host hook or an authorized delivery-only send/check; "
            "never escalate codex-wake run, which would unsandbox its command. "
            "A command it wrapped may already have run"
        ) from None
    except (OSError, WebSocketException, ValueError) as exc:
        raise RuntimeError(f"Codex native wake delivery failed ({type(exc).__name__})") from None
    finally:
        if websocket is not None:
            websocket.close()
        transport.close()


def _tool_text(result):
    content = result.get("content")
    if (isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict)
            and content[0].get("type") == "text" and isinstance(content[0].get("text"), str)):
        return content[0]["text"]
    return None


def _rejection(call, target, text):
    status = "unavailable"
    try:
        thread = call("thread/read", {"threadId": target, "includeTurns": False}).get("thread")
    except (OSError, RuntimeError, ValueError, WebSocketException):
        pass  # Keep the original rejection when recipient metadata is unavailable.
    else:
        if isinstance(thread, dict) and thread.get("id") == target and isinstance(thread.get("status"), dict):
            observed = thread["status"].get("type")
            if observed in ("active", "idle", "notLoaded", "systemError"):
                status = observed
    # Keep the native explanation on one line without replaying the MCP payload.
    reason = " ".join("".join(char if char.isprintable() else " " for char in (text or "")[:1000]).split())
    detail = f" ({reason[:300]})" if reason else ""
    if "no rollout found" in reason.lower():
        detail += " A fresh tab needs a first turn to save history."
    return MessageRejected(
        f"Codex rejected the native message{detail}. Recipient status: {status}. "
        "This send did not queue a retry. Check the recipient before trying again."
    )


class Wake:
    def __init__(self, thread, home=None):
        if os.environ.get("AGENT_BRIDGE_WORKER"):
            raise RuntimeError("Bridge owns wake delivery. Send URGENT: to your coordinator for blockers.")
        if (
            not isinstance(thread, str)
            or not thread
            or len(thread) > 200
            or any(ord(char) < 32 for char in thread)
        ):
            raise RuntimeError("Invalid Codex target thread for wake delivery")
        self.thread = thread
        self.home = Path(home or os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser()

    def check(self):
        """Preflight the target's capability without sending a notification."""
        cursor = None
        seen_cursors = set()
        with connection(self.home) as call:
            while True:
                result = call(
                    "mcpServerStatus/list",
                    {
                        "threadId": self.thread,
                        "serverName": "codex_tui",
                        "detail": "toolsAndAuthOnly",
                        "cursor": cursor,
                        "limit": 10,
                    },
                )
                servers, next_cursor = result.get("data"), result.get("nextCursor")
                if (
                    not isinstance(servers, list)
                    or "nextCursor" not in result
                    or next_cursor is not None
                    and type(next_cursor) is not str
                ):
                    raise RuntimeError("Invalid Codex MCP server list response")
                if any(
                    isinstance(server, dict)
                    and server.get("name") == "codex_tui"
                    and isinstance(server.get("tools"), dict)
                    and "send_message_to_thread" in server["tools"]
                    for server in servers
                ):
                    return
                if next_cursor is None:
                    break
                if next_cursor in seen_cursors:
                    raise RuntimeError("Invalid Codex MCP server list cursor")
                seen_cursors.add(next_cursor)
                cursor = next_cursor
        raise RuntimeError("Codex native wake delivery requires codex_tui.send_message_to_thread")

    def send(self, prompt, *, recipient=None):
        """Send once; an uncertain response must not cause an automatic duplicate."""
        validate_message(prompt)
        target = self.thread if recipient is None else Wake(recipient, self.home).thread
        submitted = False
        try:
            with connection(self.home) as call:
                submitted = True
                result = call(
                    "mcpServer/tool/call",
                    {
                        "threadId": self.thread,
                        "server": "codex_tui",
                        "tool": "send_message_to_thread",
                        "arguments": {"threadId": target, "prompt": prompt},
                    },
                )
                error, text = result.get("isError"), _tool_text(result)
                if error is True:
                    raise _rejection(call, target, text)
                if (error is not None and type(error) is not bool) or text is None:
                    raise RuntimeError("Invalid Codex native task notification receipt")
                try:
                    receipt = json.loads(text)
                except ValueError:
                    raise RuntimeError("Invalid Codex native task notification receipt") from None
                if not isinstance(receipt, dict) or receipt.get("threadId") != target:
                    raise RuntimeError("Codex native task notification targeted a different thread")
        except MessageRejected:
            raise
        except RuntimeError as exc:
            if not submitted:
                raise
            raise RuntimeError(
                f"{exc}. Delivery is unconfirmed. Inspect the recipient before resending."
            ) from None
