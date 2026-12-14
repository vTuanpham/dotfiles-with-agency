"""Record only the native main-agent effort from Claude's hook input."""

import json
import os
import re
import sys


def valid_level(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", value) is not None


def main():
    try:
        event = json.load(sys.stdin)
        effort = event.get("effort")
        level = effort.get("level") if isinstance(effort, dict) else None
        session = event.get("session_id")
        if (event.get("agent_id") or not valid_level(level)
                or not isinstance(session, str) or not session):
            return
        line = json.dumps({"session": session, "effort": level}, separators=(",", ":")) + "\n"
        fd = os.open(sys.argv[1], os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            os.write(fd, line.encode())
        finally:
            os.close(fd)
    except (OSError, ValueError, TypeError, AttributeError, IndexError):
        pass


if __name__ == "__main__":
    main()
