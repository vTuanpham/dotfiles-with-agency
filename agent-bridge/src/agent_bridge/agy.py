import json
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

from agent_accounts import agy_auth

from .core import (
    ROOT_SKILLS,
    atomic_save,
    confirm_steer,
    link,
    log,
    save,
)

TOKEN = Path(".gemini/antigravity-cli/antigravity-oauth-token")
FILE_TOOLS = ["write_file", "edit_file", "write_to_file", "replace_file_content",
              "multi_replace_file_content"]
BURN_WINDOW = 60  # seconds per transcript sample
BURN_WINDOWS = 3  # consecutive windows of model requests the stream never showed before the urgent report
# agy caps a foreground command at 10 s (run_command's WaitMsBeforeAsync schema) and has no blocking wait for
# a background one, so a model that waits for a long command polls it, one full-context request per poll.
AGY_RULE = (
    "agy backgrounds any command still running after 10 seconds, and every poll of it (tail, ps, "
    "manage_task status, re-running a summary) is a full-context model request that spends quota. "
    "Never poll. Do not start a command that may take more than two minutes: send one message with the "
    "exact command, its working directory and what output to expect, then end your turn; the coordinator "
    "runs it and resumes you with the result. Report useful progress or blockers, not repeated wait updates."
)


def transcript_path(job, conversation):
    logs = Path(job) / "home/.gemini/antigravity-cli/brain" / conversation / ".system_generated/logs"
    return logs / "transcript.jsonl"


def burn_check(job, state, mon):
    """Count native transcript requests and warn on sustained unseen activity, when available."""
    now = time.monotonic()
    if now - mon["at"] < BURN_WINDOW:
        return
    seconds, mon["at"] = round(now - mon["at"]), now
    seen, mon["seen"] = mon["seen"], False
    try:
        with transcript_path(job, state.get("conversationId", "")).open("rb") as handle:
            handle.seek(mon["offset"])
            data = handle.read()
    except OSError:
        return
    data = data[: data.rfind(b"\n") + 1]  # a half-written last line waits for the next sample
    mon["offset"] += len(data)
    requests = []
    for line in data.splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict) and "input_tokens" in row:  # a model request; tool results carry none
            requests.append(row)
    if not requests:
        mon["hidden"] = 0
        return
    context = requests[-1]["input_tokens"]
    if type(context) is int and context >= 0:  # a request's input includes its cached prefix
        state["contextTokens"] = context
    keys = ("input_tokens", "cache_read_tokens", "output_tokens")
    totals = {key: sum(r.get(key) or 0 for r in requests) for key in keys}
    log(job, "model_requests", requests=len(requests), seconds=seconds, streamed=seen, **totals)
    mon["hidden"] = 0 if seen else mon["hidden"] + 1
    if mon["hidden"] == BURN_WINDOWS:
        log(
            job,
            "quota_burn",
            level="urgent",
            message=(
                f"{len(requests)} model requests in the last {seconds}s and none streamed for "
                f"{BURN_WINDOWS} windows: the worker is likely polling a backgrounded command. "
                "Interrupt and resume it, or run that command yourself."
            ),
        )


def build_home(job, state):
    real, home = Path.home(), Path(job) / "home"
    gem, cli = home / ".gemini", home / ".gemini" / "antigravity-cli"
    cli.mkdir(parents=True, exist_ok=True)
    home.chmod(0o700)
    for entry in real.iterdir():
        if entry.name not in (".gemini", ".agy-accounts"):
            link(entry, home / entry.name)
    for entry in (real / ".gemini").iterdir() if (real / ".gemini").is_dir() else ():
        if entry.name not in ("antigravity-cli", "config"):
            link(entry, gem / entry.name)
    # agy rewrites config/projects on every run, so it is copied; the rest of config stays shared
    (gem / "config").mkdir(exist_ok=True)
    for entry in (real / ".gemini" / "config").iterdir() if (real / ".gemini" / "config").is_dir() else ():
        if entry.name == "projects":
            shutil.copytree(entry, gem / "config" / entry.name, dirs_exist_ok=True)
        else:
            link(entry, gem / "config" / entry.name)
    set_auth(job, state, state["account"])
    return home


def prepare_permissions(home, state):
    # Resume can add or revoke a root. Update the private native rules alongside --add-dir.
    write = state["sandbox"] == "workspace-write"
    roots = state["writableRoots"] if write else []
    allow = state.get("allow", [])
    grants = [f"write_file({root})" for root in roots]
    if write:
        grants.append("command(*)")
    settings = home / ".gemini/antigravity-cli/settings.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    config = json.loads(settings.read_text()) if settings.exists() else {"colorScheme": "dark"}
    permissions = config.setdefault("permissions", {})
    permissions["allow"] = [*grants, "read_file(*)", *allow]
    permissions["deny"] = list(state.get("deny", []))
    if not write:
        permissions["deny"].append("write_file(*)")
    config["trustedWorkspaces"] = [state["cwd"]]
    atomic_save(settings, config)

    # Existing homes may link the user's manifest. Replace only the job's directory entry.
    path = home / ".gemini/config/skills.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        manifest = {}
    if not isinstance(manifest, dict) or not isinstance(manifest.get("exclude", []), list):
        raise ValueError("AGY skills.json must be an object with an optional exclude list")
    excluded = manifest.setdefault("exclude", [])
    for name in ROOT_SKILLS:
        if name not in excluded:
            excluded.append(name)
    atomic_save(path, manifest)

    path = home / ".gemini/config/hooks.json"
    try:
        hooks = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        hooks = {}
    if not isinstance(hooks, dict):
        raise ValueError("AGY hooks.json must be a JSON object")
    # Refuse before ACP approval, where rejecting the same action ends the whole turn.
    tools = FILE_TOOLS.copy()
    if write:
        extra = [rule.removeprefix("write_file(")[:-1] for rule in allow
                 if rule.startswith("write_file(") and rule.endswith(")")]
        command = shlex.join([sys.executable, "-I", str(Path(__file__).with_name("agy_write.py")),
                              state["cwd"], *roots, *extra])
    else:
        if not any(rule.startswith("command(") for rule in allow):
            tools.append("run_command")
        response = json.dumps({"decision": "deny", "reason": "Read-only job. Use native file reads."})
        command = f"printf '%s\\n' {shlex.quote(response)}"
    hook = {"PreToolUse": [{
        "matcher": f"^({'|'.join(tools)})$",
        "hooks": [{"type": "command", "command": command}],
    }]}
    name = "agent-bridge-workspace" if write else "agent-bridge-read-only"
    stale = hooks.pop("agent-bridge-read-only" if write else "agent-bridge-workspace", None)
    if path.is_symlink() or stale or hooks.get(name) != hook:
        hooks[name] = hook
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_save(path, hooks)


def set_auth(job, state, account):
    token = Path(job) / "home" / TOKEN
    identity = agy_auth.export(account, token)
    state["agyAuthId"] = identity
    state["agyAuthDigest"] = agy_auth.digest(token)
    state["account"] = account


def sync_auth(job, state):
    identity, baseline = state.get("agyAuthId"), state.get("agyAuthDigest")
    token = Path(job) / "home" / TOKEN
    if not identity or not baseline:
        return True
    if not agy_auth.sync(state["account"], token, identity, baseline):
        return False
    state["agyAuthDigest"] = agy_auth.digest(token)
    return True


def resolve_steer(job, state, number, decision):
    marker = {"id": f"steer-{number}", "file": f"{number}.md"}
    if (state["backend"] != "agy" or not state.get("conversationId") or not number.isdecimal()
            or state.get("inflight") != marker):
        raise ValueError("no matching uncertain AGY steer")
    queued = job / "steer" / marker["file"]
    sent = queued.parent / "sent" / queued.name
    if (any(p.is_symlink() for p in (queued.parent, queued, sent.parent, sent))
            or queued.exists() == sent.exists() or not (queued.is_file() or sent.is_file())):
        raise ValueError("expected exactly one matching steer file")
    if decision == "sent":
        confirm_steer(job, state)
        queued.with_suffix(".queue").unlink(missing_ok=True)
    elif decision == "retry" and queued.is_file():
        state["inflight"] = None
        save(job / "state.json", state)
    else:
        raise ValueError("only a queued steer can be retried")
    log(job, "steer_resolved", file=queued.name, decision=decision)


def run(job, state, path, prompt, resume=False, compact=False):
    from .agy_acp import run as run_acp

    if resume:
        # Recover a refresh left by a killed runner. If both copies changed, the registry wins.
        sync_auth(job, state)
        set_auth(job, state, agy_auth.current())
        save(path, state)
    try:
        return run_acp(job, state, path, prompt, resume=resume, compact=compact)
    finally:
        try:
            if not sync_auth(job, state):
                log(job, "auth_refresh_conflict", level="info",
                    message="AGY login refreshed elsewhere. The next resume will use the current CLI login.")
            save(path, state)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            log(job, "auth_detached", level="urgent",
                message="AGY worker login could not be synchronized with agy-auth.")
