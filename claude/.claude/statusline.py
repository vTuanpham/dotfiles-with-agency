import json
import math
import os
import re
import subprocess
import sys
import time
from pathlib import Path

EFFORT_CACHE = Path.home() / ".cache/claude-statusline/efforts.json"


def refresh_efforts():
    """The native inventory initializes Claude without submitting a prompt."""
    result = subprocess.run(["model-guide", "models", "--backend", "claude", "--json"],
                            stdout=subprocess.PIPE, timeout=60, check=True)
    scales = {}
    for row in json.loads(result.stdout)["models"]:
        levels = row.get("efforts")
        if levels:
            scales[row["id"]] = scales[row["model"]] = levels
    if scales:
        tmp = EFFORT_CACHE.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(scales))
        tmp.replace(EFFORT_CACHE)


if sys.argv[1:] == ["--refresh-efforts"]:
    refresh_efforts()
    sys.exit(0)

d = json.load(sys.stdin)

# Catppuccin Mocha truecolor palette
MAUVE, BLUE, TEAL = (203, 166, 247), (137, 180, 250), (148, 226, 213)
GREEN, YELLOW, PEACH, RED = (166, 227, 161), (249, 226, 175), (250, 179, 135), (243, 139, 168)
PINK, LAVENDER, FLAMINGO = (245, 194, 231), (180, 190, 254), (242, 205, 205)
SUBTLE, TEXT, CRUST = (108, 112, 134), (205, 214, 244), (17, 17, 27)
SURFACE0, SURFACE1, SURFACE2 = (49, 50, 68), (69, 71, 90), (88, 91, 112)
FAMILY = {"opus": MAUVE, "sonnet": BLUE, "haiku": TEAL, "fable": PEACH}
SPARK = "▁▂▃▄▅▆▇█"
RESET = "\033[0m"
NOW = time.time()

# Nerd Font glyphs built with chr(): editors and copy/paste drop private-use characters
PL_LEFT, PL_ARROW, PL_RIGHT = chr(0xE0B6), chr(0xE0B0), chr(0xE0B4)
ICON_MODEL, ICON_FOLDER, ICON_BRANCH, ICON_PR = chr(0xF09D1), chr(0xF07C), chr(0xE0A0), chr(0xF407)
ICON_WORKTREE, ICON_AGENT, ICON_THINK, ICON_BOLT = chr(0xF0645), chr(0xF06A9), chr(0xF0EB), chr(0xF0E7)
ICON_RESET, ICON_CHECK, ICON_CROSS = chr(0xF021), chr(0xF00C), chr(0xF00D)
ICON_SUN, ICON_MOON = chr(0xF05A8), chr(0xF0594)
CARD = SURFACE0  # body colour shared by both lines


def g(*keys):
    o = d
    for k in keys:
        o = o.get(k) if isinstance(o, dict) else None
    return o


def fg(rgb, s):
    return f"\033[38;2;{rgb[0]};{rgb[1]};{rgb[2]}m{s}{RESET}"


def on(bg, fgc, s, bold=False):
    """Text on a background colour, without resetting the background mid-badge."""
    return (f"\033[{'1' if bold else '22'};38;2;{fgc[0]};{fgc[1]};{fgc[2]}m"
            f"\033[48;2;{bg[0]};{bg[1]};{bg[2]}m{s}")


def visible(s):
    return len(re.sub(r"\033\[[0-9;]*m", "", s))


def mix(a, b, t):
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b))


def ramp(t):
    """green -> yellow -> peach -> red as t goes 0..1."""
    stops = [GREEN, YELLOW, PEACH, RED]
    t = max(0.0, min(1.0, t))
    i = min(int(t * 3), 2)
    return mix(stops[i], stops[i + 1], t * 3 - i)


def bar(pct, width, bg=CARD):
    """A rounded track: gradient fill on a solid groove, so the end is always visible."""
    track = SURFACE2
    eighths = round(max(0, min(100, pct)) / 100 * width * 8)
    full, part = divmod(eighths, 8)
    colors = [ramp((i + 0.5) / width) for i in range(width)]
    out = on(bg, colors[0] if eighths else track, PL_LEFT)
    for i, c in enumerate(colors):
        if i < full:
            out += on(track, c, "█")
        elif i == full and part:
            out += on(track, c, " ▏▎▍▌▋▊▉"[part])
        else:
            out += on(track, track, " ")
    return out + on(bg, colors[-1] if full == width else track, PL_RIGHT)


def shimmer(text, base, bg):
    """A glint sweeping across the badge, animated by refreshInterval; the text stays dark."""
    pos = (NOW * 5) % (len(text) + 8) - 4
    return "".join(
        on(mix(bg, (255, 255, 255), max(0.0, 1 - abs(i - pos) / 2.5) * 0.55), base, ch, bold=True)
        for i, ch in enumerate(text)
    )


def human_tokens(n):
    return f"{n / 1e6:.1f}M".replace(".0M", "M") if n >= 1e6 else f"{n / 1e3:.0f}k"


def span(seconds):
    s = max(0, int(seconds))
    d_, h, m = s // 86400, s % 86400 // 3600, s % 3600 // 60
    return f"{d_}d{h}h" if d_ else f"{h}h{m:02d}m" if h else f"{m}m{s % 60:02d}s" if m < 10 else f"{m}m"


def effort_scale(model_id, effort):
    """The status command runs every second. Keep catalog lookups off the redraw path."""
    if not model_id:
        return []
    try:
        scales = json.loads(EFFORT_CACHE.read_text())
        levels = scales.get(model_id) or scales.get(model_id.removesuffix("[1m]"))
        if (not isinstance(levels, list) or not all(isinstance(v, str) and v for v in levels)
                or len(set(levels)) != len(levels)):
            levels = []
    except (OSError, ValueError, AttributeError):
        levels = []
    try:
        attempt = EFFORT_CACHE.with_suffix(".attempt")
        if not attempt.exists() or NOW - attempt.stat().st_mtime >= (300 if effort in levels else 60):
            attempt.parent.mkdir(parents=True, exist_ok=True)
            attempt.touch()
            subprocess.Popen([sys.executable, "-I", __file__, "--refresh-efforts"], start_new_session=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass
    return levels


def compact_window():
    """Follow the selected model's /autocompact setting on every redraw."""
    limit = g("context_window", "context_window_size")
    if type(limit) is not int or limit <= 0:
        return None
    override = os.getenv("CLAUDE_CODE_AUTO_COMPACT_WINDOW", "")
    if match := re.fullmatch(r"(\d{1,12})([kKmM]?)", override):
        n = int(match[1]) * {"": 1, "k": 1000, "m": 1_000_000}[match[2].lower()]
        return min(limit, max(100_000, n))
    config = Path(os.getenv("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    project = Path(g("workspace", "project_dir") or cwd or ".") / ".claude"
    for path in (Path("/etc/claude-code/managed-settings.json"), project / "settings.local.json",
                 project / "settings.json", config / "settings.json"):
        try:
            settings = json.loads(path.read_text())
            entry = settings.get("modelSettings", {}).get(model_id.removesuffix("[1m]"), {})
            window = entry.get("autoCompactWindow", settings.get("autoCompactWindow"))
        except (OSError, ValueError, AttributeError):
            continue
        if type(window) is int and window >= 100_000:
            return min(window, limit)
        if window == "auto":
            break
    # Claude Code's documented auto policy for native 1M models. Check against live usage below.
    return 400_000 if limit == 1_000_000 and model_id.startswith("claude-") else limit


def context_history(used, size):
    """Per-session context % samples (one per minute) for a sparkline."""
    sid = re.sub(r"[^\w-]", "", g("session_id") or "")
    if not sid:
        return []
    path = os.path.expanduser(f"~/.cache/claude-statusline/{sid}-{size}.json")
    try:
        with open(path) as f:
            hist = json.load(f)
    except (OSError, ValueError):
        hist = []
    if not hist or NOW - hist[-1][0] >= 60:
        hist.append([NOW, used])
    else:
        hist[-1][1] = used
    hist = hist[-24:]
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{os.getpid()}"
        with open(tmp, "w") as f:
            json.dump(hist, f)
        os.replace(tmp, path)
    except OSError:
        pass
    return [v for _, v in hist]


# ── line 1: powerline badges ──────────────────────────────────────────────
badges = []  # (bg, content)

model_id = g("model", "id") or ""
model = g("model", "display_name") or "Claude"
family = next((v for k, v in FAMILY.items() if k in (model_id + model).lower()), LAVENDER)
badges.append((family, on(family, CRUST, f" {ICON_MODEL} ") + shimmer(model, CRUST, family) + on(family, CRUST, " ")))

effort = g("effort", "level")
meter = ""
if effort:
    levels = effort_scale(model_id, effort)
    lvl = levels.index(effort) + 1 if effort in levels else 0
    meter = on(CARD, TEXT, " ") + ("".join(
        on(CARD, ramp(i / max(1, len(levels) - 1)) if i < lvl else SUBTLE, "●" if i < lvl else "○")
        for i in range(len(levels))
    ) if lvl else on(CARD, SUBTLE, "–")) + on(CARD, TEXT, " ")
if g("thinking", "enabled"):
    meter += on(CARD, PINK, f"{ICON_THINK} ")
if g("fast_mode"):
    meter += on(CARD, YELLOW, f"{ICON_BOLT} ")
if meter:
    badges.append((CARD, meter))

cwd = g("workspace", "current_dir") or g("cwd") or ""
home = os.path.expanduser("~")
shown = "~" + cwd[len(home):] if cwd.startswith(home) else cwd
bits = shown.rstrip("/").split("/")
shown = "/".join(bits[-2:]) if len(bits) > 2 else shown
if shown:
    badges.append((BLUE, on(BLUE, CRUST, f" {ICON_FOLDER} {shown} ", bold=True)))

git = ""
try:
    st = subprocess.run(
        # --no-optional-locks: the timeout can kill git mid-refresh, which would leave .git/index.lock.
        ["git", "--no-optional-locks", "-C", cwd or ".", "status", "--porcelain=v1", "-b",
         "--untracked-files=no"],
        capture_output=True, text=True, timeout=0.4,
    ).stdout.splitlines()
except Exception:
    st = []
if st and st[0].startswith("## "):
    head = st[0][3:]
    branch = head.split("...")[0].replace("No commits yet on ", "")
    git = on(TEAL, CRUST, f" {ICON_BRANCH} {branch}", bold=True)
    if m := re.search(r"ahead (\d+)", head):
        git += on(TEAL, CRUST, f" ⇡{m[1]}")
    if m := re.search(r"behind (\d+)", head):
        git += on(TEAL, CRUST, f" ⇣{m[1]}")
    if dirty := len(st) - 1:
        git += on(TEAL, (210, 15, 57), f" ●{dirty}", bold=True)
    git += on(TEAL, CRUST, " ")
if wt := g("worktree", "name") or g("workspace", "git_worktree"):
    git += on(TEAL, CRUST, f"{ICON_WORKTREE} {wt} ")
if pr := g("pr", "number"):
    mark = {"approved": f" {ICON_CHECK}", "changes_requested": f" {ICON_CROSS}"}.get(g("pr", "review_state"), "")
    git += on(TEAL, CRUST, f"{ICON_PR} #{pr}{mark} ", bold=True)
if git:
    badges.append((TEAL, git))

extras = ""
if agent := g("agent", "name"):
    extras += on(SURFACE1, PEACH, f" {ICON_AGENT} {agent} ")
if (style := g("output_style", "name")) and style != "default":
    extras += on(SURFACE1, LAVENDER, f" {style} ")
if vim := g("vim", "mode"):
    extras += on(SURFACE1, YELLOW, f" {vim} ", bold=True)
if extras:
    badges.append((SURFACE1, extras))

hour = time.localtime(NOW).tm_hour
clock = f" {ICON_SUN if 6 <= hour < 18 else ICON_MOON} {time.strftime('%H:%M', time.localtime(NOW))} "
badges.append((CARD, on(CARD, FLAMINGO, clock)))

def prompt_cache():
    """Read the main conversation's native cache observation."""
    cache = g("prompt_cache")
    if not isinstance(cache, dict) or cache.get("caching_observed") is not True:
        return None
    ttl = {"5m": 300, "1h": 3600}.get(cache.get("ttl"))
    if ttl is None:
        return None
    if cache.get("warm") is False:
        return 0, ttl
    expires = cache.get("expires_at")
    if cache.get("warm") is not True or isinstance(expires, bool) or not isinstance(expires, (int, float)) or not math.isfinite(expires):
        return None
    return min(ttl, max(0.0, expires - NOW)), ttl


# ── line 2: one continuous gauge pill on the card colour ─────────────────
divider = on(CARD, SURFACE2, " │ ")
gauges = []

size = compact_window()
tokens = g("context_window", "total_input_tokens")
used = g("context_window", "used_percentage")
if used is None and type(left := g("context_window", "remaining_percentage")) in (int, float):
    used = 100 - left
if type(used) in (float, int) and math.isfinite(used) and used >= 0:
    # Launch-only overrides can be invisible to the script. Trust the native percentage.
    if size and type(tokens) is int and abs(100 * tokens / size - used) > 1:
        size = None
    seg = on(CARD, SUBTLE, " ctx ") + bar(used, 10) + on(CARD, ramp(used / 100), f" {used:.0f}%", bold=True)
    if size:
        seg += on(CARD, SUBTLE, f"/{human_tokens(size)}")
    hist = context_history(used, size)[-12:]  # the last twelve minutes
    lo, hi = min(hist, default=0), max(hist, default=0)
    if hi - lo >= 1:  # scaled to its own range; hidden while usage is flat
        seg += on(CARD, TEXT, " ") + "".join(
            on(CARD, ramp(v / 100), SPARK[round((v - lo) / (hi - lo) * 7)]) for v in hist
        )
    gauges.append(seg)
elif size:
    gauges.append(on(CARD, SUBTLE, f" ctx {human_tokens(size)}"))

if (cache := prompt_cache()) is not None:  # how long this session's prompt cache stays warm; a turn refreshes it
    left, ttl = cache
    # the time left, coloured as it runs down, instead of a bar
    gauges.append(on(CARD, SUBTLE, "cache ") + (on(CARD, ramp(1 - left / ttl), span(left), bold=True) if left > 0 else on(CARD, RED, "cold", bold=True)))

for key, label in (("five_hour", "5h"), ("seven_day", "7d"), ("spend_limit", "$")):
    pct = g("rate_limits", key, "used_percentage")
    if pct is None:
        continue
    seg = on(CARD, SUBTLE, f"{label} ") + bar(pct, 4) + on(CARD, ramp(pct / 100), f" {pct:.0f}%", bold=True)
    if resets := g("rate_limits", key, "resets_at"):
        seg += on(CARD, SUBTLE, f" {ICON_RESET}{span(resets - NOW)}")
    gauges.append(seg)

cost = g("cost", "total_cost_usd")
added, removed = g("cost", "total_lines_added"), g("cost", "total_lines_removed")
tail = []
if cost:
    tail.append(on(CARD, GREEN, f"${cost:.2f}"))
if added or removed:
    tail.append(on(CARD, GREEN, f"+{added or 0}") + on(CARD, RED, f" −{removed or 0}"))
if tail:
    gauges.append(on(CARD, SURFACE2, " · ").join(tail))

# ── assemble: two rounded pills joined by a tree connector ────────────────
# Half-round caps stacked in the same column pinch into a notch, so the gauge
# pill is indented under the connector and the two right ends are kept apart.
body1 = ""
for i, (bg, content) in enumerate(badges):
    nxt = badges[i + 1][0] if i + 1 < len(badges) else None
    body1 += content + (on(nxt, bg, PL_ARROW) if nxt else "")
body2 = divider.join(gauges) + on(CARD, TEXT, " ") if gauges else ""

if body2:
    lead1, lead2 = "╭─", "╰───"
    end1, end2 = len(lead1) + visible(body1), len(lead2) + visible(body2)
    if abs(end1 - end2) < 2:  # nudge the longer pill so the caps don't touch
        pad = on(CARD, TEXT, " " * (2 - abs(end1 - end2)))
        body1, body2 = (body1 + pad, body2) if end1 >= end2 else (body1, body2 + pad)
    print(fg(SURFACE2, lead1) + fg(family, PL_LEFT) + body1 + RESET + fg(CARD, PL_RIGHT))
    print(fg(SURFACE2, lead2) + fg(CARD, PL_LEFT) + body2 + RESET + fg(CARD, PL_RIGHT))
else:
    print(fg(family, PL_LEFT) + body1 + RESET + fg(CARD, PL_RIGHT))
