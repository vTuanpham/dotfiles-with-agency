"""Exercise Orbit over its stdio MCP entry point."""

import importlib.util
import json
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

PROVIDER = Path(__file__).resolve().parents[1] / "codex/.codex/statusline.py"
SNAPSHOT_KEY = "com.openai/codex-statusline-state"
URI = "ui://orbit-statusline/footer"


def read(state):
    return "resources/read", {"uri": URI, "_meta": {SNAPSHOT_KEY: state}}


def leaves(node):
    if isinstance(node, str):
        return [node] if node.strip() else []
    return [leaf for child in node["children"] for leaf in leaves(child)]


class OrbitTests(unittest.TestCase):
    def test_switching_threads_changes_the_footer(self):
        active = {
            "app": {"cli_version": "0.175.0"},
            "thread": {
                "agent": {"state": "thinking"},
                "model": {"display_name": "Test Model", "reasoning_level": "high"},
                "workspace": {"cwd": "/work/observatory"},
                "usage": {"context": {"used_percentage": 63}},
            },
            "account": {
                "rate_limits": [{
                    "limit_id": "codex",
                    "primary_limit": {
                        "window_minutes": 300, "used_percent": 83, "resets_at": int(time.time()) + 4200,
                    },
                    "secondary_limit": {"window_minutes": 10080, "used_percent": 101, "resets_at": 0},
                }],
            },
        }
        fresh = {
            "thread": {
                "agent": {"state": "ready"},
                "model": {"display_name": "Other Model"},
                "workspace": {"cwd": "/work/new\nproject"},
            },
        }
        requests = [("tools/list", {}), read(active), read(fresh)]
        output = subprocess.run(
            [sys.executable, "-u", PROVIDER],
            input="".join(
                json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params}) + "\n"
                for i, (method, params) in enumerate(requests)
            ),
            capture_output=True, text=True, check=True, timeout=3,
        ).stdout
        listing, active_read, fresh_read = [json.loads(line)["result"] for line in output.splitlines()]
        tool, = listing["tools"]
        self.assertEqual(tool["name"], "statusline")
        self.assertEqual(
            tool["_meta"]["openai/ui"]["entrypoints"], [{"type": "statusline", "resourceUri": URI}],
        )

        trees = []
        for reply in (active_read, fresh_read):
            resource, = reply["contents"]
            self.assertEqual((resource["uri"], resource["mimeType"]), (URI, "application/json"))
            trees.append(json.loads(resource["text"]))
        self.assertEqual(leaves(trees[0]), [
            "◐", "Test Model", "high", "5h▰▱▱▱17%", "7d▱▱▱▱0%",
            "ctx▰▱▱▱37%", "↻5h·1h10m", "⌂\N{NO-BREAK SPACE}observatory",
        ])
        self.assertEqual(trees[1], "○ Other Model  ⌂\N{NO-BREAK SPACE}newproject")
        _, short_window, week, *_ = [node for node in trees[0]["children"][0]["children"]
                                     if isinstance(node, dict)]
        self.assertEqual(short_window["props"]["color"], "yellow")
        self.assertEqual(week["props"]["color"], "red")

    def test_crew_counts_stay_with_the_displayed_thread(self):
        spec = importlib.util.spec_from_file_location("orbit_statusline", PROVIDER)
        orbit = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(orbit)
        snapshot = {
            "schema_version": 1,
            "owners": [
                {"id": "ours", "root_backend": "codex", "root_session_id": "one"},
                {"id": "theirs", "root_backend": "claude", "root_session_id": "one"},
            ],
            "jobs": [
                {"owner": owner, "state": state, "stall": {"state": stall},
                 "retired_at": retired, "awaiting_root": awaiting}
                for owner, state, stall, retired, awaiting in (
                    ("ours", "blocked_on_question", "ok", None, False),
                    ("ours", "waiting_for_root", "known", None, False),
                    ("ours", "running", "stalled", None, False),
                    ("ours", "running", "ok", None, False),
                    ("ours", "paused", "ok", None, False),
                    ("ours", "retrying", "ok", None, False),
                    ("ours", "idle", "inactive", None, True),
                    ("ours", "retired", "inactive", "yesterday", False),
                    ("theirs", "running", "ok", None, False),
                )
            ],
        }
        one = {"app": {"cli_version": "0.175.0"}, "thread": {"id": "one"}}
        two = {"app": {"cli_version": "0.175.0"}, "thread": {"id": "two"}}
        probe = subprocess.CompletedProcess([], 0, stdout=json.dumps(snapshot))
        with patch.object(orbit.subprocess, "run", return_value=probe) as run:
            self.assertEqual(leaves(orbit.render(one)), ["Codex"])
            orbit.CREW.pending.result(timeout=2)
            self.assertEqual(leaves(orbit.render(one)), ["Codex", "?2", "!1", "●1", "↻1", "⌁1", "✓1"])
            self.assertEqual(run.call_args.args[0][-2:], ["--root", "codex:one"])
            self.assertEqual(leaves(orbit.render(two)), ["Codex"])
            orbit.CREW.pending.result(timeout=2)
            self.assertEqual(leaves(orbit.render(two)), ["Codex"])
        orbit.CREW.executor.shutdown()


if __name__ == "__main__":
    unittest.main()
