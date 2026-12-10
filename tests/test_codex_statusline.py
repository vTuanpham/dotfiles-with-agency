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
    return [leaf for child in node.get("children", ()) for leaf in leaves(child)]


def load_orbit():
    spec = importlib.util.spec_from_file_location("orbit_statusline", PROVIDER)
    orbit = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(orbit)
    return orbit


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
        activity, *content = leaves(trees[0])
        self.assertIn(activity, list("◐◓◑◒"))
        self.assertEqual(content, [
            "Test Model", "high", "observatory",
            "🧠", "━━", "────", "37%",
            "◈", "5h", "╸", "───", "17%", "↻1h10m", "7d", "────", "0%",
        ])
        self.assertEqual(trees[1], "○ Other Model  newproject")
        self.assertEqual(trees[0]["type"], "row")
        self.assertEqual([child["type"] for child in trees[0]["children"]], ["text", "text", "text"])
        codex = trees[0]["children"][2]["children"]
        percents = {node["children"][0]: node["props"]["color"] for node in codex
                    if isinstance(node, dict) and node["children"][0].endswith("%")}
        self.assertEqual(percents, {"17%": "#f9e2af", "0%": "#f38ba8"})

    def test_worker_marks_and_context_trend_stay_with_the_displayed_thread(self):
        orbit = load_orbit()
        snapshot = {
            "schema_version": 1,
            "owners": [
                {"id": "ours", "root_backend": "codex", "root_session_id": "one"},
                {"id": "theirs", "root_backend": "claude", "root_session_id": "one"},
            ],
            "jobs": [
                {"owner": owner, "backend": "claude", "state": state, "stall": {"state": stall},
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
        def probe(command, **_):
            if command[0] == "codex-wake":
                value = ["running", "idle"] if command[-1] == "one" else []
            else:
                value = snapshot
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps(value))

        with patch.object(orbit.subprocess, "run", side_effect=probe) as run:
            self.assertEqual(leaves(orbit.render(one)), ["○", "Codex"])
            orbit.CREW.pending.result(timeout=2)
            orbit.NATIVE.pending.result(timeout=2)
            self.assertEqual(leaves(orbit.render(one)), [
                "○", "Codex", "◉", "◆", "↻1", "⌁1", "✓1", "○1", "?2", "!1",
            ])
            self.assertIn(["--root", "codex:one"], [item.args[0][-2:] for item in run.call_args_list])
            self.assertIn(["--thread", "one"], [item.args[0][-2:] for item in run.call_args_list])
            self.assertEqual(leaves(orbit.render(two)), ["○", "Codex"])
            orbit.CREW.pending.result(timeout=2)
            orbit.NATIVE.pending.result(timeout=2)
            self.assertEqual(leaves(orbit.render(two)), ["○", "Codex"])
        inventory = {"models": [{"id": "test", "efforts": ["low", "medium", "high", "xhigh", "max", "ultra"]}]}
        probe = subprocess.CompletedProcess([], 0, stdout=json.dumps(inventory))
        with patch.object(orbit.subprocess, "run", return_value=probe):
            model = {"id": "test", "reasoning_level": "high"}
            orbit.effort_indicator(model)
            orbit.EFFORT_INVENTORY.result(timeout=2)
            indicator = orbit.effort_indicator(model)
            self.assertEqual([node["children"][0] for node in indicator], ["●●●", "○○○"])
            self.assertEqual([node["props"]["color"] for node in indicator], ["#94e2d5", "#585b70"])
            self.assertEqual(leaves(orbit.item(*orbit.effort_indicator({**model, "id": "unknown"}))), ["high"])
        orbit.EXECUTOR.shutdown()
        self.assertEqual(orbit.context_trend("one", 99, 1), "")
        self.assertEqual(orbit.context_trend("one", 75, 2), "█▁")
        self.assertEqual(orbit.context_trend("two", 80, 3), "")

    def test_cached_harness_quota_keeps_pools_and_unknown_values(self):
        orbit = load_orbit()
        accounts = ({
            "backend": "claude", "account": "01", "active": True, "freshness": "stale",
            "windows": [{"label": "h", "window_minutes": 300, "remaining_percent": None}],
        }, {
            "backend": "agy", "account": "a1", "active": False, "freshness": "fresh",
            "windows": [
                {"label": "gemini-weekly", "window_minutes": 10080, "pool_id": "gemini-weekly",
                 "source_window": "weekly", "remaining_percent": 100},
                {"label": "3p-5h", "pool_id": "3p-5h", "source_window": "5h", "remaining_percent": 1},
            ],
        }, {"backend": "opencode", "account": "current", "active": False, "freshness": "unknown", "windows": []})
        first, extra = orbit.cached_quota_lines(accounts)
        self.assertEqual([orbit.plain(node) for node in first],
                         ["◆01~ 5h ?", "✦a1 G.7d ━━━━ 100%", "○~ ?"])
        self.assertEqual([orbit.plain(node) for node in extra], ["✦a1 3p.5h ──── 1%"])
        active, inactive = first[0]["children"][1], first[1]["children"][1]
        self.assertEqual((active["props"]["weight"], inactive["props"]["weight"]), ("bold", "normal"))

    def test_many_accounts_stay_within_the_node_limit(self):
        orbit = load_orbit()
        accounts = tuple({
            "backend": "claude", "account": f"{index:02}", "active": index == 0, "freshness": "fresh",
            "windows": [{"label": "5h", "window_minutes": 300, "remaining_percent": 50}] * 4,
        } for index in range(20))
        state = {"app": {"cli_version": "0.175.0"}, "thread": {"workspace": {"cwd": "/work"}}}
        with patch.object(orbit.ACCOUNTS, "read", return_value=accounts):
            tree = orbit.render(state)
        orbit.EXECUTOR.shutdown()
        self.assertEqual(tree["type"], "row")
        self.assertLessEqual(orbit.nodes(tree), orbit.NODE_LIMIT)


if __name__ == "__main__":
    unittest.main()
