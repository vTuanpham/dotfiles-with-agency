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
            "Test Model", "high", "┊ ", chr(0xF07C), "observatory", "┊ ", "Ctx ", "37%",
            "┊ ", "◈", "h ", "17%", "▰", "▱▱▱", " ↻1h10m", "w ", "0%", "▱▱▱▱",
        ])
        self.assertEqual(trees[1], f"○ Other Model ┊ {chr(0xF07C)} newproject")
        line, margin = trees[0]["children"]
        self.assertEqual(margin["type"], "spacer")
        self.assertEqual(trees[0]["props"], {"wrap": "nowrap", "gap": 12})
        self.assertEqual(line["props"]["rowGap"], 0)
        codex = line["children"][-1]["children"]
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
                {"owner": owner, "backend": "claude", "name": "audit", "state": state, "stall": {"state": stall},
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
                value = [{"state": "running", "name": "Nova"}, {"state": "idle"}] if command[-1] == "one" else []
            else:
                value = snapshot
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps(value))

        with patch.object(orbit.subprocess, "run", side_effect=probe) as run:
            self.assertEqual(leaves(orbit.render(one)), ["○", "Codex"])
            orbit.CREW.pending.result(timeout=2)
            orbit.NATIVE.pending.result(timeout=2)
            crew = orbit.plain(orbit.render(one))
            self.assertIn("Crew !1 ↻1 ⌁1 ✓1 ○1 ●2 ✳ audit ? input", crew)
            mixed = [orbit.Worker("running", "native", "Nova"), orbit.Worker("running", "claude", "audit")]
            self.assertEqual(list(map(orbit.plain, orbit.crew_fields(mixed, 0))),
                             ["┊ Crew", "◉ Nova", "┊ ✳ audit"])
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
            state = {"thread": {"model": model}}
            orbit.render(state)
            orbit.EFFORT_INVENTORY.pending.result(timeout=2)
            orbit.render(state)
            indicator = orbit.effort_indicator("test", "high")
            self.assertEqual(orbit.plain(orbit.item(*indicator)), "●●●○○○")
            self.assertEqual([node["props"]["color"] for node in indicator],
                             [orbit.TEAL, orbit.GREEN, orbit.AMBER, orbit.TRACK])
            inventory["models"][0]["efforts"] = ["quiet", "high", "deep", "steady", "a", "b", "c", "d", "e"]
            probe.stdout = json.dumps(inventory)
            model["reasoning_level"] = "d"
            self.assertEqual(orbit.render(state), "○ Codex d")
            orbit.EFFORT_INVENTORY.pending.result(timeout=2)
            self.assertEqual(orbit.render(state), "○ Codex ●●●●●●●●○")
            model["reasoning_level"] = "high"
            self.assertEqual(orbit.render(state), "○ Codex ●●○○○○○○○")
            model["id"] = "unknown"
            self.assertEqual(orbit.render(state), "○ Codex high")
            orbit.EXECUTOR.shutdown()
        self.assertEqual(orbit.context_trend("one", 99, 1), "")
        self.assertEqual(orbit.context_trend("one", 75, 2), "█▁")
        self.assertEqual(orbit.context_trend("two", 80, 3), "")

    def test_native_details_wrap_as_units_and_share_one_model_catalog(self):
        orbit = load_orbit()
        state = {"app": {"cli_version": "0.178.0"}, "thread": {
            "model": {"id": "parent", "reasoning_level": "low"}, "id": "root",
        }}
        rows = [
            {"state": "running", "task": "check_layout", "name": "Nova", "model": "gpt-6-demo",
             "reasoningEffort": "deep", "createdAt": 500, "preview": "private"},
            {"state": "input", "name": "Sky", "model": "other", "reasoningEffort": "new", "createdAt": 900},
        ]
        catalog = {"models": [{"id": "parent", "efforts": ["low", "high"]},
                              {"id": "gpt-6-demo", "efforts": ["low", "medium", "deep", "extra"]}]}
        def probe(command, **_):
            value = rows if command[0] == "codex-wake" else catalog
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps(value))

        with (patch.object(orbit.subprocess, "run", side_effect=probe) as run,
              patch.object(orbit.time, "time", return_value=638),
              patch.object(orbit.CREW, "read", return_value=())):
            workers = orbit.native_workers("root")
            with patch.object(orbit.NATIVE, "read", return_value=workers):
                orbit.render(state)
                orbit.EFFORT_INVENTORY.pending.result(timeout=2)
                tree = orbit.render(state)
            self.assertEqual([c.args[0][0] for c in run.call_args_list], ["codex-wake", "model-guide"])
        orbit.EXECUTOR.shutdown()
        fields = tree["children"][0]["children"]
        self.assertEqual(list(map(orbit.plain, fields)), [
            "○ Codex ●○", "┊ Crew", "◉ Sky ? input Other new", "┊ ◉ check layout 6 Demo ●●●○ 2m",
        ])
        mixed = [*workers, orbit.Worker("running", "claude", "audit")]
        for now, expected in [(640, "check layout"), (650, "audit")]:
            summary, urgent, running = map(orbit.plain, orbit.crew_fields(mixed, now))
            self.assertEqual(summary, "┊ Crew ●1")
            self.assertIn("Sky ? input", urgent)
            self.assertIn(expected, running)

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
                {"label": "3p-5h", "pool_id": "3p-5h", "source_window": "5h", "remaining_percent": 1,
                 "resets": "2026-01-01T01:00:00Z"},
            ],
        }, {"backend": "opencode", "account": "current", "active": False, "freshness": "unknown", "windows": []})
        groups = orbit.cached_quotas(accounts, 1767225600)
        self.assertEqual([orbit.plain(node) for node in groups],
                         ["┊ ✳ Claude 01~ h ?", "┊ ✦ Agy a1 G·w 100% ▰▰▰▰  3p·h 1% ▱▱▱▱ ↻1h00m", "┊ ◫ OpenCode ?"])
        active, inactive = groups[0]["children"][2], groups[1]["children"][2]
        self.assertEqual((active["props"]["weight"], inactive["props"]["weight"]), ("bold", "normal"))
        second = {**accounts[1], "account": "a2", "windows": [{"label": "7d", "remaining_percent": 42}]}
        accounts[1]["windows"].extend([
            {"label": "weekly", "pool_id": "3p-weekly", "source_window": "weekly", "remaining_percent": 50},
            {"label": "5h", "pool_id": "3p-5h", "source_window": "5h", "remaining_percent": 25},
        ])
        grouped = " ".join(map(orbit.plain, orbit.cached_quotas((*accounts, second), 1767225600)))
        self.assertTrue(grouped.startswith("┊ ✳ Claude 01~ h ? ┊ ✦ Agy"))
        self.assertEqual(grouped.count("Agy"), 1)
        self.assertEqual(grouped.count("a1"), 1)
        self.assertIn("3p·w 50% ▰▰▱▱ h 25%", grouped)
        self.assertLess(grouped.index("h 25%"), grouped.index("a2"))
        self.assertTrue(grouped.endswith("a2 w 42% ▰▰▱▱ ┊ ◫ OpenCode ?"))

    def test_quota_cache_then_due_refresh_and_account_states(self):
        orbit = load_orbit()
        base = {"backend": "codex", "account": "01", "active": True, "freshness": "stale",
                "windows": [{"label": "7d", "remaining_percent": None}]}
        blocked = {**base, "active": False, "last_refresh_status": "unauthorized"}
        current = {**base, "freshness": "fresh", "windows": [{"label": "7d", "remaining_percent": 83}]}
        readings = [current, {**blocked, "account": "02"}, {**blocked, "account": "03"},
                    {**base, "backend": "claude", "windows": [], "status": "relogin required"},
                    {**current, "backend": "opencode", "windows": [], "status": "no Console workspace"}]

        def probe(command, **kwargs):
            self.assertEqual(kwargs["cwd"], "/work")
            rows = readings if command[1] == "refresh" else [base]
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps({"schema_version": 1, "quotas": rows}))

        with patch.object(orbit.subprocess, "run", side_effect=probe) as run:
            self.assertEqual(orbit.quota_readings("/work"), ())
            orbit.ACCOUNTS.pending.result(timeout=2)
            orbit.REFRESH.pending.result(timeout=2)
            result = orbit.quota_readings("/work")
            self.assertEqual(result, tuple(readings))
            self.assertCountEqual([call.args[0] for call in run.call_args_list], [
                ["agent-accounts", "snapshot"], ["agent-accounts", "refresh", "--backend", "all", "--if-stale"],
            ])
        orbit.EXECUTOR.shutdown()
        groups = orbit.cached_quotas(result, 0)
        line = " ".join(map(orbit.plain, groups))
        self.assertIn("Codex 01 w 83% ▰▰▰▱", line)
        self.assertIn("02 03", line)
        self.assertEqual(line.count("sign in"), 2)
        self.assertEqual(orbit.account_issue({**readings[-2], "status": "cswap stale"})[0], "↻ cswap add")
        self.assertIn("OpenCode ∅", line)
        self.assertEqual(orbit.account_issue({**readings[-1], "freshness": "stale"})[0], "~∅")
        self.assertEqual(orbit.account_issue({**readings[-2], "status": "no credentials"}), orbit.account_issue(readings[-2]))
        self.assertNotIn("?", line)

    def test_many_accounts_stay_within_the_node_limit(self):
        orbit = load_orbit()
        accounts = tuple({
            "backend": "claude", "account": f"{index:02}", "active": index == 0, "freshness": "fresh",
            "windows": [{"label": "5h", "window_minutes": 300, "remaining_percent": 50}] * 4,
        } for index in range(20))
        state = {"app": {"cli_version": "0.175.0"}, "thread": {"workspace": {"cwd": "/work"}}}
        with patch.object(orbit, "quota_readings", return_value=accounts):
            tree = orbit.render(state)
        orbit.EXECUTOR.shutdown()
        self.assertEqual(tree["children"][0]["type"], "row")
        self.assertEqual(tree["children"][0]["props"]["wrap"], "wrap")
        self.assertIn("Claude 00", orbit.plain(tree))
        self.assertLessEqual(orbit.nodes(tree), orbit.NODE_LIMIT)

    def test_workspace_and_usage(self):
        orbit = load_orbit()
        output = b"# branch.head sky\n# branch.ab +2 -3\n1 .M tracked\n2 R. renamed\nu UU conflict\n"
        with patch.object(orbit.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, output)):
            branch, = orbit.git_status("/work")
        self.assertEqual(orbit.plain(branch), f"{orbit.BRANCH} sky ↑2 ↓3 ●3")
        thread = {"model": {"display_name": "GPT-6.2 Sol", "service_tier": "fast"},
                  "usage": {"context": {"used_percentage": 10, "context_window_size": 272000},
                            "cost": {"total_cost_usd": 1.59}}}
        self.assertEqual(orbit.render({"thread": thread}), f"○ 6.2 Sol {orbit.BOLT} ┊ Ctx 90%/272k $1.59")


if __name__ == "__main__":
    unittest.main()
