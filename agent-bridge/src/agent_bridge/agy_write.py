"""Guard AGY native file tools before ACP approval, including implicit temporary paths."""

import json
import sys
from pathlib import Path


def permitted(event, cwd, roots):
    try:
        args = event["toolCall"]["args"]
        paths = [args[key] for key in ("Path", "TargetFile") if key in args]
        if len(paths) != 1 or not isinstance(paths[0], str) or not paths[0].strip():
            return False
        path = Path(cwd) / paths[0]
        if ".." in path.parts or "~" in path.parts:
            return False
        resolved = path.resolve()
        return any(root == "*" or (
            Path(root).is_absolute() and path.is_relative_to(root) and resolved.is_relative_to(root)
        ) for root in roots)
    except (KeyError, TypeError, ValueError, OSError, RuntimeError):
        return False


if __name__ == "__main__":
    if not permitted(json.load(sys.stdin), sys.argv[1], sys.argv[2:]):
        print(json.dumps({"decision": "deny", "reason": "Use a file path inside a job writable root."}))
