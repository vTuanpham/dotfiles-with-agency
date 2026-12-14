"""Exercise the native statusline payloads without touching live session state."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1] / "claude/.claude"
NOW = 1_000_000


def render(payload, scales=None, settings=None, override=""):
    script = ROOT / "statusline.py"
    with tempfile.TemporaryDirectory() as home:
        config = Path(home) / ".claude"
        config.mkdir()
        (config / "settings.json").write_text(json.dumps(settings or {}))
        if scales is not None:
            cache = Path(home) / ".cache/claude-statusline"
            cache.mkdir(parents=True)
            (cache / "efforts.json").write_text(json.dumps(scales))
            (cache / "efforts.attempt").touch()
        result = subprocess.run(
            [sys.executable, "-c", "import runpy,sys,time; time.time=lambda:1000000; runpy.run_path(sys.argv[1])", str(script)],
            input=json.dumps(payload), text=True, capture_output=True, check=True,
            cwd=home, env={**os.environ, "HOME": home, "CLAUDE_CONFIG_DIR": str(config),
                           "CLAUDE_CODE_AUTO_COMPACT_WINDOW": override},
        ).stdout
    return re.sub(r"\x1b\[[0-9;]*m", "", result)


class StatuslineTests(unittest.TestCase):
    def test_context_follows_the_selected_auto_compact_window(self):
        settings = {"autoCompactWindow": 500_000, "modelSettings": {
            "claude-a": {"autoCompactWindow": "auto"}, "claude-b": {"autoCompactWindow": 1_000_000}}}
        for model, pct, override, size in (("a", 25, "", "400k"), ("b", 10, "", "1M"),
                                           ("c", 20, "", "500k"), ("a", 40, "250k", "250k")):
            payload = {"model": {"id": "claude-" + model}, "context_window": {
                "context_window_size": 1_000_000, "total_input_tokens": 100_000, "used_percentage": pct}}
            self.assertIn(f"{pct}%/{size}", render(payload, settings=settings, override=override))
        self.assertIn("ctx 200k", render({"context_window": {
            "context_window_size": 200_000, "total_input_tokens": 0, "used_percentage": None}}, settings=settings))
        self.assertIn("ctx 128k", render({"context_window": {"context_window_size": 128_000}}))
        self.assertIn("25%", render({"context_window": {"remaining_percentage": 75}}))
        self.assertNotIn("25%/", render({"context_window": {
            "context_window_size": 1_000_000, "total_input_tokens": 50_000, "used_percentage": 25}}))

    def test_native_cache_lifetimes_and_expiry(self):
        for ttl, left, text in (("1h", 2820, "47m"), ("5m", 120, "2m00s"), ("1h", -1, "cold")):
            with self.subTest(ttl=ttl, left=left):
                output = render({"prompt_cache": {"caching_observed": True, "warm": True,
                                "ttl": ttl, "expires_at": NOW + left}})
                self.assertIn("cache ", output)
                self.assertIn(text, output)

    def test_native_cache_cold_and_unreported(self):
        self.assertIn("cold", render({"prompt_cache": {
            "caching_observed": True, "warm": False, "ttl": "1h", "expires_at": None}}))
        for cache in (None, {}, {"caching_observed": False},
                      {"caching_observed": True, "warm": True, "ttl": "1h", "expires_at": True},
                      {"caching_observed": True, "warm": True, "ttl": "1h", "expires_at": None}):
            with self.subTest(cache=cache):
                self.assertNotIn("cache ", render({"prompt_cache": cache}))

    def test_zero_quota_and_effective_effort_are_visible(self):
        payload = {"model": {"id": "example"}, "effort": {"level": "xhigh"},
                   "rate_limits": {"five_hour": {"used_percentage": 0}}}
        output = render(payload, {"example": ["low", "medium", "high", "xhigh", "max"]})
        self.assertIn("●●●●○", output)  # Wake's effort dots: four of the five levels lit, no word
        self.assertNotIn("xhigh", output)
        unknown = render({"effort": {"level": "turbo"}})
        self.assertIn("–", unknown)
        self.assertNotIn("turbo", unknown)
        self.assertRegex(output, r"5h .* 0%")

    def test_effort_uses_the_current_models_order_and_size(self):
        scales = {"new": ["quiet", "deep", "high", "warp", "x", "y", "z"], "solo": ["deep"]}
        for model, expected in (("new[1m]", "●●○○○○○"), ("solo", "●"), ("unknown", "–")):
            output = render({"model": {"id": model}, "effort": {"level": "deep"}}, scales)
            self.assertIn(expected, output)
            self.assertEqual(output.count("●") + output.count("○"), len(expected.strip("–")))


if __name__ == "__main__":
    unittest.main()
