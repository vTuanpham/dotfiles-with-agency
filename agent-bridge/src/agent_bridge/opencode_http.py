"""The loopback API of a private OpenCode v2 worker."""

import base64
import http.client
import json
import re
from contextlib import contextmanager
from urllib.parse import urlsplit


class NativeMessagePending(RuntimeError):
    """The requested native object does not exist."""


def session_path(session):
    if not isinstance(session, str) or not re.fullmatch(r"ses_[A-Za-z0-9_-]{1,196}", session):
        raise ValueError("invalid OpenCode session ID")
    return "/api/session/" + session


@contextmanager
def connect(url, password, timeout):
    parsed = urlsplit(url)
    if (parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port
            or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment):
        raise ValueError("invalid OpenCode worker server address")
    auth = base64.b64encode(("opencode:" + password).encode()).decode()
    connection = http.client.HTTPConnection("127.0.0.1", parsed.port, timeout=timeout)
    try:
        yield connection, {"Authorization": "Basic " + auth}
    finally:
        connection.close()


def native_request(url, password, method, path, body=None, *, timeout=2):
    with connect(url, password, timeout) as (connection, headers):
        connection.request(method, path, json.dumps(body) if body is not None else None,
                           {**headers, "Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status == 404:
            raise NativeMessagePending()
        if response.status == 204:
            return None
        if response.status != 200:
            raise RuntimeError(f"OpenCode worker request rejected (HTTP {response.status})")
        if response.getheader("Content-Type", "").split(";")[0] != "application/json":
            raise ValueError("invalid OpenCode worker response")
        raw = response.read(8388609)
        if len(raw) > 8388608:
            raise ValueError("OpenCode worker response too large")
        data = json.loads(raw)
        if not isinstance(data, dict) or "data" not in data:
            raise ValueError("invalid OpenCode worker response")
        return data["data"]


@contextmanager
def events(url, password):
    def read(stream):
        while line := stream.readline(8388609):
            if len(line) > 8388608:
                raise ValueError("OpenCode worker event too large")
            if line.startswith(b"data:"):
                event = json.loads(line[5:])
                if isinstance(event, dict):
                    yield event

    with connect(url, password, 300) as (connection, headers):
        connection.request("GET", "/api/event", headers=headers)
        with connection.getresponse() as stream:
            content_type = stream.getheader("Content-Type", "").split(";")[0]
            if stream.status != 200 or content_type != "text/event-stream":
                raise RuntimeError("OpenCode event subscription failed")
            yield read(stream)
