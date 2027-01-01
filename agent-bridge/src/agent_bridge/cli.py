import argparse
import json
import os
import sys
import time
from contextlib import ExitStack, nullcontext
from importlib.metadata import version
from pathlib import Path

from agent_models import reference
from agent_resources import resources
from agent_session.peer import address

from . import (
    agy,
    claude,
    codex,
    gpu,
    groups,
    login,
    opencode,
    opencode_input,
    owner_binding,
    retirement,
    retries,
    status,
    status_render,
    waiting,
    worker_input,
)
from .acknowledgements import acknowledge, event_lines
from .assessment import DEFAULT_DECLARED_WAIT_SECONDS, SILENCE_SECONDS
from .core import (
    ARCHIVE,
    JOBS,
    LARGE_CONTEXT,
    POLL,
    WORKER_FLAG,
    configured_pass_env,
    job_caps,
    load_state,
    lock_runner,
    log,
    make_steer,
    resolve_job,
    runner_finished,
    save,
    stamp,
    steer_lock,
)
from .watch import watch

BACKENDS = {"codex": codex, "agy": agy, "claude": claude, "opencode": opencode}
SESSION_KEYS = {"codex": "threadId", "claude": "sessionId", "opencode": "sessionId", "agy": "conversationId"}
ROOT_COMMANDS = {"start", "resume", "steer", "resolve-steer", "interrupt", "stop"}


def watch_seconds(value):
    try:
        return int(value)
    except ValueError:
        short = value[:24] + ("…" if len(value) > 24 else "")
        raise argparse.ArgumentTypeError(
            f"invalid --watch value {short!r}; put text before --watch, use --watch=SECONDS, "
            "or use --prompt-file"
        ) from None


WATCH = {
    "nargs": "?",
    "const": 1800,
    "type": watch_seconds,
    "metavar": "SECONDS",
    "help": (
        "run detached and wait for the first urgent event (default: 1800s); a Codex watch may "
        "continue past that timeout while a reminder is scheduled"
    ),
}


def record_root(job):
    owner = Path(job).parent
    owner_binding.record(owner, root_identity())


def root_identity():
    return owner_binding.identity()


def updated_writable_roots(state, add, remove):
    if state["sandbox"] != "workspace-write":
        raise RuntimeError("writable root changes require workspace-write")
    if "" in add or "" in remove:
        raise ValueError("writable root paths must not be empty")
    additions = [Path(path).expanduser().resolve() for path in add]
    removals = {str(Path(path).expanduser().resolve()) for path in remove}
    for path in additions:
        if not path.is_dir():
            raise ValueError(f"writable root is not an existing directory: {path}")
    if str(Path(state["cwd"]).resolve()) in removals:
        raise ValueError("the job's working directory is always writable in workspace-write mode")
    added = [str(path) for path in additions]
    if removals.intersection(added):
        raise ValueError("cannot add and remove the same writable root")
    return [root for root in dict.fromkeys([*state["writableRoots"], *added]) if root not in removals]


def switch_text(switch):
    return ", ".join(f"{key}={switch[key]}" for key in ("model", "effort") if switch.get(key))


def clear_pending_switch(job, state_path):
    state = load_state(job)
    if state.pop("pendingSwitch", None) is not None:
        save(state_path, state)


def session_bindings():
    """Export identity metadata only, never prompts, credentials or account settings."""
    result = []
    if not JOBS.is_dir():
        return {"version": 1, "sessions": result}
    for path in sorted(JOBS.glob("*/*/state.json")):
        try:
            if (path.is_symlink() or not path.resolve().is_relative_to(JOBS.resolve())
                    or path.stat().st_size > 1048576):
                continue
            state = load_state(path.parent)
            if state.get("retiredAt"):
                continue
            backend = state.get("backend")
            identifier = state.get(SESSION_KEYS.get(backend))
            title = state.get("title", "")
            parent = state.get("parent")
            if (backend not in SESSION_KEYS or type(identifier) is not str or not identifier
                    or len(identifier) > 200 or type(title) is not str or len(title) > 1000):
                continue
            if parent is not None and (type(parent) is not dict or set(parent) != {"backend", "session_id"}
                    or parent["backend"] not in SESSION_KEYS or type(parent["session_id"]) is not str
                    or not parent["session_id"] or len(parent["session_id"]) > 200):
                parent = None
            result.append({"backend": backend, "session_id": identifier,
                           "job": path.parent.parent.name + "/" + path.parent.name,
                           "title": title, "parent": parent})
        except (OSError, ValueError, TypeError, AttributeError):
            continue
    return {"version": 1, "sessions": result}


def events(job, offset=0):
    return [event for _, event in event_lines(Path(job), offset)]


def print_input_receipt(name, job, offset, runner, steer=None):
    kind = "steer_sent" if steer else "prompt_accepted"
    accepted = False
    details = []
    try:
        accepted = any(event["kind"] == kind and (not steer or event.get("file") == steer.name)
                       for _, event in event_lines(job, offset))
        state = load_state(job)
        for label, key in (("session", SESSION_KEYS.get(state.get("backend"))),
                           ("model", "resolvedModel"), ("effort", "effectiveEffort")):
            value = state.get(key)
            if isinstance(value, str) and 0 < len(value) <= 200 and value.isprintable():
                details.append(f"{label}={value}")
    except (OSError, ValueError, TypeError):
        pass  # A failed observation must not turn an admitted request into a failed command.
    request = f"steer {steer.stem}" if steer else "input"
    receipt = f"{request} accepted" if accepted else f"{request} awaiting native confirmation"
    observed = f" (last recorded {' '.join(details)})" if details else ""
    print(f"{name}: {runner}; {receipt}{observed}", file=sys.stderr, flush=True)


def unanswered_urgent(job):
    from .status_inputs import unanswered

    history = events(job)
    pending = unanswered(Path(job), history)
    if pending:
        # A device grant requires a fresh launcher. Leave the alert pending but release the runner.
        last = next((e for e in reversed(history) if e["kind"] in {"message", "question"}), {})
        if gpu.requested(last.get("text")):
            return 0
    return pending


def linger(job, state, state_path, backend):
    if state.get("autoAnswers", 0) >= 2 or not unanswered_urgent(job):
        return
    wait = max(0, int(os.environ.get("AGENT_BRIDGE_ROOT_WAIT", "20"))) * 60
    deadline = time.monotonic() + wait
    state["runnerPid"] = os.getpid()
    save(state_path, state)
    log(job, "root_wait", level="info", minutes=int(wait // 60))
    while True:
        if (job / "stop").exists():
            (job / "stop").unlink()
            log(job, "stopped")
            return
        queued = sorted((job / "steer").glob("[0-9]*.md"))
        if queued:
            state = load_state(job)
            state["autoAnswers"] = 0
            save(state_path, state)
            retries.run(job, state, state_path, backend, "", True, {})
            if not unanswered_urgent(job):
                return
            deadline = time.monotonic() + wait
        if time.monotonic() >= deadline:
            state = load_state(job)
            if state.get("autoAnswers", 0) >= 2:
                return
            state["autoAnswers"] = state.get("autoAnswers", 0) + 1
            save(state_path, state)
            make_steer(
                job,
                f"Root is unavailable (no reply in {int(wait // 60)} min). Take the most conservative "
                "reasonable choice for your open question, record it as a decision in your final report, "
                "and continue.",
            )
            log(job, "root_absent", level="urgent", minutes=int(wait // 60), count=state["autoAnswers"])
            retries.run(job, state, state_path, backend, "", True, {})
            if not unanswered_urgent(job):
                return
            deadline = time.monotonic() + wait
        time.sleep(POLL)


def result_text(job, all_messages=False):
    evs = events(job)
    ends = [i for i, e in enumerate(evs)
            if e.get("kind") == "turn_completed" and e.get("purpose") != "compact"]
    if ends and any(e.get("kind") == "message" for e in evs[ends[-1] + 1 :]):
        start, end = ends[-1] + 1, len(evs)
    else:
        start = ends[-2] + 1 if len(ends) > 1 else 0
        end = ends[-1] + 1 if ends else len(evs)
    messages = (
        [str(e.get("text", "")) for e in evs if e.get("kind") == "message"]
        if all_messages
        else [str(e.get("text", "")) for e in evs[start:end] if e.get("kind") == "message"]
    )
    return "\n\n".join(text for text in messages if text)


def require_choice(state, switch, compact, acknowledged, login_changed, job):
    """Stop a model or login change that needs a decision first. A small or unknown context needs none."""
    model = switch.get("model")
    context = state.get("contextTokens")
    if (compact or acknowledged or not isinstance(context, int) or context <= LARGE_CONTEXT
            or not (login_changed or model and model != state.get("model"))):
        return
    size = f"about {round(context / 1000)}k tokens"
    if login_changed:  # compacting on the new login reads everything there first: do it on the old one
        raise RuntimeError(
            f"The login changed and the context is {size}; the new login would read all of it without a "
            f"warm cache. Switch back to the previous login, run `agent-bridge compact {job}` there, switch "
            f"to the new login again, then `agent-bridge resume {job}` (compacting on the new login would "
            "read it all there first). If the previous login is out of quota it cannot compact: add "
            "--no-compact to continue on the new login. A restart ends background commands. "
            "See `agent-bridge compact --help`.")
    raise RuntimeError(
        f"The context is {size}; the new model would read all of it without a warm cache. Add --compact "
        f"to compact on {state.get('model') or 'the current model'} first (spends its quota, a summary "
        "replaces detail; the switch applies only if that succeeds) or --no-compact to switch now (full "
        "prefill). A restart ends background commands. See `agent-bridge resume --help`.")


def run_with_linger(
    job, state, state_path, backend, prompt, resume, extra, runner_fd=None, *,
    root_prompt=False, then=None,
):
    """`then` = (model/effort switch, prompt, root_prompt), applied only once the compaction here succeeds."""
    try:
        while True:
            live_path = job / "live.jsonl"
            before = live_path.stat().st_size if live_path.exists() else 0
            try:
                completed = retries.run(
                    job, state, state_path, backend, prompt, resume, extra, root_prompt=root_prompt
                )
            except Exception:
                if then is not None and extra.get("compact"):
                    clear_pending_switch(job, state_path)
                raise
            if not completed:
                if then is not None and extra.get("compact"):
                    clear_pending_switch(job, state_path)
                return
            if then is not None and extra.get("compact"):
                switch, prompt, root_prompt = then
                if not any(e.get("kind") == "compacted" for e in events(job, before)):
                    clear_pending_switch(job, state_path)
                    if switch:
                        log(job, "error", level="urgent",
                            message=("compaction was not confirmed; model switch and follow-up "
                                     "were not applied"))
                        return
                    extra, then = {}, None
                    continue
                state = load_state(job)
                state.update(switch)
                if "effort" in switch:
                    state.pop("effectiveEffort", None)
                if "model" in switch:
                    state.pop("resolvedModel", None)
                state.pop("pendingSwitch", None)
                save(state_path, state)
                if switch:
                    log(job, "model_switch_ready", level="info",
                        message=f"compaction complete; next turn uses {switch_text(switch)}")
                extra, then = {}, None
                continue
            if any(e.get("kind") in {"root_steer", "root_prompt"} for e in events(job, before)):
                state["autoAnswers"] = 0
                save(state_path, state)
            if not extra.get("compact"):
                linger(job, state, state_path, backend)
            with steer_lock(job):
                stopped = any(e.get("kind") == "stopped" for e in events(job, before))
                if (runner_fd is not None and not extra.get("compact") and not stopped
                        and list((job / "steer").glob("[0-9]*.md"))):
                    state = load_state(job)
                    state["autoAnswers"] = 0
                    save(state_path, state)
                    prompt, resume = "", True
                    root_prompt = False
                    continue
                runner_finished(load_state(job), state_path)
                if runner_fd is not None:
                    os.close(runner_fd)
                    runner_fd = None
                return
    finally:
        if runner_fd is not None:
            with steer_lock(job):
                try:
                    runner_finished(load_state(job), state_path)
                finally:
                    os.close(runner_fd)


def read_prompt(prompt_file):
    """--prompt-file PATH, or '-' for stdin. Stdin is never sniffed: harnesses hand commands an open,
    never-closing pipe, so an implicit read would block forever."""
    text = sys.stdin.read() if prompt_file == "-" else Path(prompt_file).read_text(encoding="utf-8")
    if not text.strip():
        raise RuntimeError(f"empty prompt from {prompt_file}")
    return text.strip()


GUIDES = Path(__file__).with_name("guide")


def guide(*names):
    """Read the maintained workflow, plan reference or backend notes on demand."""
    return "\n\n".join((GUIDES / f"{name}.md").read_text(encoding="utf-8").strip() for name in names)


def startup_tail(path, offset):
    try:
        with path.open("rb") as stream:
            stream.seek(max(offset, os.fstat(stream.fileno()).st_size - 2000))
            return stream.read(2000).decode(errors="replace").strip()
    except OSError:
        return ""


def main():
    os.environ.setdefault("AGENT_RESOURCES_SLICE", "codex.slice")
    worker = bool(os.environ.get(WORKER_FLAG))
    if worker and sys.argv[1:] in (["--help"], ["-h"]):
        print(guide("worker"))
        return
    if (
        worker
        and len(sys.argv) > 1
        and not any(flag in sys.argv[1:] for flag in ("-h", "--help"))
        and sys.argv[1] in {*ROOT_COMMANDS, "input", "compact",
                            "retire", "handoff", "restore", "purge", "gc", "sessions", "ack", "group"}
    ):
        print("agent-bridge: delegated workers can't drive agent-bridge jobs", file=sys.stderr)
        raise SystemExit(2)
    p = argparse.ArgumentParser(
        prog="agent-bridge",
        description="Run delegated jobs; jobs are named <owner>/<name>.",
        epilog=(
            "Workflow: start ... --watch in a background terminal; keep working.\n"
            "Steer delivers to running jobs and resumes idle jobs; --queue only queues.\n"
            "Read result, verify the work, then retire when its context is no longer needed.\n\n"
            "Details: <command> --help for flags; start --help for backend notes.\n"
            "Guides: guide workflow for Bridge execution; model-guide for shared model references.\n"
            "Storage: ~/.local/state/agent-bridge/jobs (or $AGENT_BRIDGE_HOME/jobs)."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--version", action="version", version=version("agent-bridge"))
    sub = p.add_subparsers(dest="command", required=True, metavar="COMMAND")
    g = sub.add_parser("guide", help="read workflow, model, subscription, source or status guidance")
    g.add_argument("topic", nargs="?",
                   choices=("workflow", "worker", "status", "messages"), help="omit for your role")
    msg = sub.add_parser("message", help="native messages between existing sessions (no job takeover)")
    actions = msg.add_subparsers(dest="message_action", required=True)
    actions.add_parser("whoami", help="print this agent's native reply address")
    actions.add_parser("list", help="list native sessions and their working directories as JSON")
    register = actions.add_parser("register", help="register this agy session's private API connection")
    register.add_argument("--from-hook", nargs=3, help=argparse.SUPPRESS)
    actions.add_parser("agy-hook", help="handle Antigravity root run_command registration")
    agy_launch = actions.add_parser("agy-launch", help="launch and register a local Antigravity terminal")
    agy_launch.add_argument("agy_args", nargs=argparse.REMAINDER)
    send = actions.add_parser("send", help="send once through the recipient's native agent-message API")
    send.add_argument("target", help="HARNESS:SESSION_ID; exact native ID, never a title")
    body = send.add_mutually_exclusive_group(required=True)
    body.add_argument("--text", help="message text")
    body.add_argument("--text-file", help="UTF-8 text path, or '-' for explicit stdin")
    sub.add_parser(
        "sessions", help="export native job identities as JSON (no transcripts)",
        description="Export native job identities across owners as JSON (no transcript data).",
    )
    snapshot = sub.add_parser("status", help="versioned harness-neutral status snapshot")
    snapshot.add_argument("owner", nargs="*", help="optional owner or owner/job filters")
    snapshot.add_argument("--root", type=address, metavar="HARNESS:SESSION_ID",
                          help="only jobs currently bound to this exact root session")
    view = snapshot.add_mutually_exclusive_group()
    view.add_argument("--json", action="store_true", help="emit the version 1 JSON contract")
    view.add_argument("--messages", action="store_true",
                      help="include recent peer conversation previews in text output")
    snapshot.add_argument("--storage", action="store_true", help="scan sizes and expired retirement safety")
    snapshot.add_argument("--no-quotas", action="store_true",
                          help="skip account caches for a bounded status probe")
    wait = sub.add_parser("waiting", help="declare a bounded silent wait for this worker")
    action = wait.add_mutually_exclusive_group(required=True)
    action.add_argument("--on", choices=waiting.KINDS)
    action.add_argument("--clear", action="store_true")
    wait.add_argument("--for", dest="duration", type=groups.duration,
                      default=DEFAULT_DECLARED_WAIT_SECONDS, help="expected duration, at most 2h")
    wait.add_argument("--note", default="", help="short reason, at most 80 printable characters")
    wait.add_argument("--peer", help="sibling job name for a peer/dependency wait")
    s = sub.add_parser(
        "start",
        help="create a job and run its first turn",
        epilog=(guide("codex", "agy", "claude", "opencode")
                if len(sys.argv) > 1 and sys.argv[1] == "start"
                and any(flag in sys.argv[2:] for flag in ("-h", "--help")) else None),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    s.add_argument("job", help="job as <owner>/<name>")
    s.add_argument("--backend", choices=BACKENDS, required=True, help="worker harness to run")
    s.add_argument(
        "--title", required=True, help="3-48 characters on one line; cannot be only the backend name"
    )
    s.add_argument("--cwd", required=True, help="worker working directory")
    s.add_argument(
        "--sandbox",
        choices=("read-only", "workspace-write"),
        required=True,
        help=(
            "read-only restricts writes and commands per backend; workspace-write permits writes in cwd and "
            "writable roots; "
            "network access depends on the backend"
        ),
    )
    s.add_argument("--model", help=(
        "backend model ID; omitted: native configured model; required for OpenCode's retention check"))
    s.add_argument("--effort", help=(
        "reasoning effort/variant; omitted: native default, reported when available"))
    s.add_argument("--memory", help="per-job scope cap, such as 4G; default CODEX_JOB_MEMORY_MAX or 2500M")
    s.add_argument("--cpu", help="per-job scope cap, such as 400%%; defaults to CODEX_JOB_CPU_QUOTA or 300%%")
    s.add_argument(
        "--writable-root", action="append", help="extra writable directory; workspace-write only, repeatable"
    )
    s.add_argument("--gpu", action="store_true", default=None,
                   help="use for WSL CUDA tasks. Grants only /dev/dxg inside the workspace-write sandbox")
    s.add_argument(
        "--config",
        action="append",
        help=(
            "Codex override key=value; values parse as JSON when possible "
            '(e.g. web_search="live"); repeatable'
        ),
    )
    s.add_argument("--prompt-file", help="read prompt from PATH or '-' for stdin; default is <job>/prompt.md")
    s.add_argument("--detach", action="store_true", help="run in the background and return the job path")
    s.add_argument("--watch", **WATCH)
    s.add_argument("--group", type=groups.name, help="root-owned completion wake group")
    recover = sub.add_parser("resolve-steer", help="resolve AGY delivery after checking the transcript")
    recover.add_argument("job", help="job as <owner>/<name>")
    recover.add_argument("number", help="exact queued number, including leading zeros")
    recover.add_argument("decision", choices=("sent", "retry"), help="confirm or leave queued for resume")
    r = sub.add_parser(
        "resume", help="continue the same job/session; queued steers take precedence; --model changes model",
        description=(
            "Continue the same job/session. Changing model: --model M [--effort E]. Above 150k tokens of "
            "context (ctx=… on watch and owners) a new model reads it all without a warm cache, so add "
            "--compact (compacts on the current model first; M applies only if that succeeds) or "
            "--no-compact (switch now, full prefill). Changing login (cswap, codex-auth, agy-auth): run "
            "`compact` first; resume stops above 150k if the login differs from the job's last run, unless "
            "--no-compact. At or below 150k neither needs a word."))
    r.add_argument("job", help="job as <owner>/<name>")
    r.add_argument("--model", help="switch model starting on the next turn")
    r.add_argument("--effort", help="switch effort or variant starting on the next turn")
    for parser in (s, r):
        scope = "AGY or OpenCode" if parser is s else "OpenCode"
        parser.add_argument("--allow", action="append", metavar="RULE", help=f"{scope} tool rule; repeatable")
        parser.add_argument("--deny", action="append", metavar="RULE",
                            help=f"{scope} tool rule; deny takes precedence; repeatable")
    r.add_argument("--gpu", action=argparse.BooleanOptionalAction,
                   help="grant or remove WSL CUDA access on the next backend launch")
    choice = r.add_mutually_exclusive_group()
    choice.add_argument("--compact", action="store_true",
                        help="compact on the current model first; --model/--effort apply once it succeeds")
    choice.add_argument("--no-compact", action="store_true",
                        help=f"switch without compacting; required above {LARGE_CONTEXT // 1000}k tokens")
    r.add_argument("--memory", help="memory cap for the next runner launch, such as 4G")
    r.add_argument("--cpu", help="CPU cap for the next runner launch, such as 400%%")
    r.add_argument("--prompt-file", help="read follow-up from PATH or '-' for stdin")
    r.add_argument("--detach", action="store_true", help="run in the background and return the job path")
    r.add_argument("--watch", **WATCH)
    r.add_argument("--group", type=groups.name, help="set the completion wake group for this job")
    gp = sub.add_parser("group", help="root-owned completion batching policy and membership")
    gc = gp.add_subparsers(dest="group_action", required=True)
    gs = gc.add_parser("set", help="configure a group before launching its members")
    gs.add_argument("owner")
    gs.add_argument("name")
    gs.add_argument("--wake", choices=("each", "all", "quiet"), required=True)
    gs.add_argument("--settle", type=groups.duration, default=60,
                    help="completion settle window (default 60s)")
    gs.add_argument("--remind", type=groups.duration, default=900,
                    help="unread reminder (default 15m; off disables)")
    gs.add_argument("--max-wait", type=groups.duration, help="all policy deadline, such as 30m")
    gs.add_argument("--repeat-reminders", action="store_true",
                    help="repeat reminders with exponential backoff")
    gs.add_argument("--members", nargs="*", default=[], help="declare member job names before launch")
    gl = gc.add_parser("list", help="show effective group policies")
    gl.add_argument("owner")
    clear = gc.add_parser("clear", help="reset a group's policy to the defaults")
    clear.add_argument("owner")
    clear.add_argument("name")
    ga = gc.add_parser("assign", help="set a group without resuming the job")
    ga.add_argument("job")
    ga.add_argument("name")
    gu = gc.add_parser("unassign", help="return a job to its owner's ungrouped policy")
    gu.add_argument("job")
    st = sub.add_parser("steer", help="send a message; resume idle jobs automatically")
    st.add_argument("job", help="job as <owner>/<name>")
    st.add_argument("text", nargs="?", help="steer text (use either this or --prompt-file)")
    st.add_argument("--prompt-file", help="read steer from PATH or '-' for stdin")
    st.add_argument("--gpu", action="store_true", help="grant WSL CUDA when launching the idle worker")
    for parser in (r, st):
        parser.add_argument("--writable-root", action="append", default=[], metavar="PATH",
                            help="grant an existing path at launch (workspace-write only, repeatable)")
        parser.add_argument("--remove-writable-root", action="append", default=[], metavar="PATH",
                            help="remove an extra grant at launch (workspace-write only, repeatable)")
    delivery = st.add_mutually_exclusive_group()
    delivery.add_argument("--queue", action="store_true", help="queue only; do not start an idle job")
    delivery.add_argument(
        "--watch", nargs="?", const=1800, metavar="SECONDS",
        help="run detached, then stay until the first urgent event (default: 1800 seconds)",
    )
    native_input = sub.add_parser("input", help="list or answer a worker's pending native input")
    native_input.add_argument("job", help="job as <owner>/<name>")
    native_input.add_argument("id", nargs="?", help="request ID from the list")
    reply = native_input.add_mutually_exclusive_group()
    reply.add_argument("--once", dest="decision", action="store_const", const="once",
                       help="approve this request when offered")
    reply.add_argument("--always", dest="decision", action="store_const", const="always",
                       help="save a permission when offered")
    reply.add_argument("--deny", dest="decision", action="store_const", const="reject",
                       help="decline the request")
    reply.add_argument("--answer", metavar="JSON", help="field values for a native form")
    for name in ("interrupt", "stop", "compact"):
        descriptions = {
            "interrupt": "request that the current turn end without stopping the job",
            "stop": "stop the job runner",
            "compact": "compact idle worker history; run it before changing a login when ctx= is shown",
        }
        details = {
            "compact": (
                "Compact idle worker history. For a job over 150k tokens of context (ctx=… on watch and "
                "owners), run this BEFORE changing its login: if you already switched, switch back, "
                "compact, then switch again and resume. Compacting after the switch reads the whole "
                "context on the new login first. If the old login is out of quota it cannot compact: "
                "resume with --no-compact. Compacting spends the current login's quota, a summary "
                "replaces detail, and a restart ends background commands."),
        }
        text = details.get(name, descriptions[name])
        sub.add_parser(name, help=descriptions[name], description=text).add_argument(
            "job", help="job as <owner>/<name>"
        )
    sub.add_parser("owners", help="list owners, running jobs and unanswered urgent events")
    sub.add_parser("handoff", help="transfer one owner namespace to this root session").add_argument(
        "owner", help="owner whose jobs this root will take over"
    )
    peers = sub.add_parser("peers", help="show sibling activity, outcomes and queued messages")
    peers.add_argument("job", nargs="?", help="job used to select the owner; defaults to AGENT_BRIDGE_JOB")
    result = sub.add_parser("result", help="print messages from a job's final turn")
    result.add_argument("job", help="job as <owner>/<name>")
    result.add_argument("--all", action="store_true", help="print every message from every turn")
    ack = sub.add_parser("ack", help="acknowledge urgent events displayed by watch")
    ack.add_argument("owner", nargs="+", help="owner or <owner>/<name>")
    gc = sub.add_parser("gc", help="preview expired retirements and completed jobs inactive for 14 days",
                        description="Preview daily cleanup. Only --apply permanently removes job data.")
    gc.add_argument("--apply", action="store_true", help="archive and permanently delete eligible jobs")
    retire = sub.add_parser("retire", help="archive and hide a stopped job; restorable until purged")
    retire.add_argument("job", nargs="+", help="one or more jobs as <owner>/<name>")
    retire.add_argument("--keep-days", type=int, default=14,
                        help="days before purge eligibility (default: 14)")
    retire.add_argument("--purge", action="store_true", help="delete job data immediately; irreversible")
    sub.add_parser("restore", help="reactivate a retired job with its original session").add_argument("job")
    sub.add_parser("purge", help="delete expired retired jobs; archived reports remain").add_argument(
        "job", nargs="?", help="one <owner>/<name>; omit for all expired retired jobs"
    )
    w = sub.add_parser("watch", help="watch jobs under one or more owners, or a specific job")
    w.add_argument("owner", nargs="+", help="owner or <owner>/<name>")
    w.add_argument(
        "--until-event",
        action="store_true",
        help="show actionable events and wake on completion, failure, questions or urgent messages",
    )
    w.add_argument("--include-info", action="store_true",
                   help="also wake on routine messages, slow/stall notices and other informational events")
    w.add_argument(
        "--stall-min",
        type=int,
        default=SILENCE_SECONDS // 60,
        help="override the snapshot classifier's silence threshold, in minutes",
    )
    w.add_argument(
        "--timeout",
        type=int,
        help="wait limit before exit 124; Codex continues through scheduled unread reminders",
    )
    if len(sys.argv) > 1:
        flags = sys.argv[2:sys.argv.index("--")] if "--" in sys.argv[2:] else sys.argv[2:]
        if sys.argv[1] == "steer" and any(arg.split("=", 1)[0] == "--message" for arg in flags):
            st.error("steer takes the message as a positional argument: agent-bridge steer <job> 'message'")
    a, extras = p.parse_known_args()
    if extras:
        if a.command == "steer" and a.text is None and len(extras) == 1 and not extras[0].startswith("-"):
            a.text = extras[0]
        elif a.command == "steer":
            st.error(
                "steer accepts one text; put text before --watch, use --watch=SECONDS, or use --prompt-file"
            )
        else:
            p.error(f"unrecognized arguments: {' '.join(extras)}")
    if a.command == "steer":
        if a.queue and a.gpu:
            st.error("--gpu starts an idle worker and cannot be used with --queue; use resume --gpu")
        if a.queue and (a.writable_root or a.remove_writable_root):
            st.error("writable root changes cannot be used with --queue; use resume to change access")
        if isinstance(a.watch, str):
            watch_value = a.watch
            try:
                a.watch = int(watch_value)
            except ValueError:
                if a.text is None and a.prompt_file is None:
                    a.text, a.watch = watch_value, 1800
                else:
                    try:
                        watch_seconds(watch_value)
                    except argparse.ArgumentTypeError as error:
                        st.error(str(error))
            else:
                if a.text is not None and a.text.isdecimal():
                    st.error(
                        "ambiguous numeric steer text with --watch seconds; put text before --watch, "
                        "use --watch=SECONDS, or use --prompt-file"
                    )
    runner_fd = None
    root_guard = ExitStack()
    try:
        if a.command == "message":
            from . import messages

            if a.message_action == "whoami":
                print(messages.identity())
                return
            if a.message_action == "list":
                data = messages.sessions()
            elif a.message_action == "agy-launch":
                from .agy_terminal import launch

                args = a.agy_args
                args = args[1:] if args[:1] == ["--"] else args
                if not args:
                    raise ValueError("AGY launcher requires the native executable path")
                return launch(args[0], args[1:])
            elif a.message_action == "agy-hook":
                from .agy_messages import registration_hook

                data = registration_hook(json.load(sys.stdin))
            elif a.message_action == "register":
                from . import agy_messages

                data = agy_messages.register(a.from_hook)
            elif a.message_action == "send":
                text = read_prompt(a.text_file) if a.text_file else a.text
                data = messages.send(a.target, text)
            print(json.dumps(data, allow_nan=False))
            return
        if a.command == "waiting":
            from .status_model import DeclaredWait

            identity = os.environ.get("AGENT_BRIDGE_JOB")
            if not os.environ.get(WORKER_FLAG) or not identity:
                raise ValueError("waiting requires the worker's AGENT_BRIDGE_JOB environment")
            job = resolve_job(identity)
            if a.clear:
                if a.peer or a.note or any(arg.split("=", 1)[0] == "--for" for arg in sys.argv):
                    raise ValueError("--clear cannot be combined with declaration fields")
                waiting.write(job, None)
                print("waiting: cleared")
            else:
                peer = f"{job.parent.name}/{a.peer}" if a.peer else None
                if peer and (peer == identity or not (resolve_job(peer) / "state.json").is_file()):
                    raise ValueError("peer must be another existing sibling job")
                value = DeclaredWait(a.on, a.note, stamp(), a.duration, peer)
                if waiting.write(job, value):
                    log(job, "waiting_declared")
                print(f"waiting: {a.on} for {a.duration}s")
                if peer:
                    target = resolve_job(peer)
                    state = load_state(target)
                    live = status.runner_source(target, state)
                    if state.get("retiredAt") or state.get("inflight") and not live:
                        print(f"Ask root to inspect {peer} before retrying.")
                    elif not live:
                        print(f"{peer} has no runner. " + status_render.wake_hint(peer))
            return
        if a.command == "group":
            groups.require_root()
            if a.group_action in {"assign", "unassign"}:
                job = resolve_job(a.job)
                if not (job / "state.json").is_file():
                    raise ValueError("group assignment requires an existing job")
                with owner_binding.access(job.parent, root_identity()):
                    groups.assign(job, a.name if a.group_action == "assign" else None)
                print(f"group: {a.job} assigned to {a.name if a.group_action == 'assign' else '@ungrouped'}")
            else:
                owner = resolve_job(f"{groups.name(a.owner)}/placeholder").parent
                if a.group_action == "set":
                    if a.settle is None:
                        raise ValueError("settle needs a duration; use 0s for immediate each")
                    from .status_model import WakePolicy

                    policy = WakePolicy(a.wake, a.settle, a.remind, a.max_wait, a.repeat_reminders)
                    with owner_binding.access(owner, root_identity()):
                        groups.configure(owner, a.name, policy, a.members)
                    print(f"group: {a.owner}/{a.name} wake={a.wake} settle={a.settle}s")
                elif a.group_action == "clear":
                    with owner_binding.access(owner, root_identity()):
                        groups.clear(owner, a.name)
                    print(f"group: {a.owner}/{a.name} reset to each with 60s settle and 15m reminders")
                else:
                    data = groups.settings(owner, [])
                    from dataclasses import asdict

                    print(f"{a.owner}/@ungrouped "
                          + json.dumps(asdict(groups.DEFAULT_POLICY), sort_keys=True))
                    labels = set(data["policies"]) | {row["group"] for row in data["members"].values()}
                    for label in sorted(labels):
                        raw = data["policies"].get(label, asdict(groups.DEFAULT_POLICY))
                        print(f"{a.owner}/{label} " + json.dumps(raw, sort_keys=True))
            return
        if a.command == "guide":
            topic = a.topic if a.topic in {"worker", "status", "messages"} else "overview"
            print(guide("worker" if worker and topic == "overview" else topic))
            return
        if a.command == "status":
            snapshot = status.Collector(JOBS).collect(
                a.owner, storage=a.storage, include_quotas=not a.no_quotas, root_session=a.root,
            )
            if a.json:
                print(json.dumps(snapshot.to_dict(), allow_nan=False))
            else:
                print(status_render.pressure(snapshot.pressure, snapshot.heavy))
                for job in snapshot.jobs:
                    if not job.retired_at:
                        print(status_render.job_status(job))
                if a.messages:
                    for line in status_render.peer_conversations(snapshot):
                        print(line)
                print(f"unacknowledged completions: {snapshot.unacknowledged_completions}; "
                      f"oldest age={snapshot.oldest_unacknowledged_completion_age_seconds}s")
                for notice in snapshot.group_events:
                    print(status_render.group_notice(notice))
            return
        if a.command == "gc":
            from .cleanup import sweep

            return sweep(JOBS, ARCHIVE, result_text, a.apply)
        if a.command == "retire":
            jobs = [resolve_job(name) for name in a.job]
            if len(set(jobs)) != len(jobs):
                raise RuntimeError("retire job list contains duplicates")
            for job in jobs:
                with owner_binding.access(job.parent, root_identity()):
                    print(retirement.retire(job, ARCHIVE, result_text, a.keep_days, a.purge))
            return
        if a.command == "sessions":
            print(json.dumps(session_bindings()))
            return
        if a.command == "handoff":
            owner = resolve_job(f"{groups.name(a.owner)}/placeholder").parent
            owner_binding.handoff(owner, root_identity())
            print(f"handoff: {a.owner} now belongs to this root")
            return
        if a.command == "purge" and not a.job:
            failed = False
            for path in sorted(JOBS.glob("*/*/state.json")):
                try:
                    job = resolve_job(str(path.parent))
                    with owner_binding.access(job.parent, root_identity()):
                        if retirement.purge_due(load_state(job)):
                            print(retirement.purge(job))
                except (OSError, ValueError, RuntimeError) as exc:
                    print(f"skipped {path.parent.parent.name}/{path.parent.name}: {exc}", file=sys.stderr)
                    failed = True
            if failed:
                raise SystemExit(1)
            return
        if a.command == "start":
            if note := reference.warning():
                print(note, file=sys.stderr)
            a.title = a.title.strip()
            if (
                not 3 <= len(a.title) <= 48
                or len(a.title.splitlines()) != 1
                or a.title.casefold() == a.backend.casefold()
            ):
                raise RuntimeError(
                    "--title must be 3-48 characters on one line and cannot be just the backend name"
                )
        if a.command == "watch":
            if not watch(a.owner, a.until_event, a.stall_min, a.timeout, include_info=a.include_info):
                raise SystemExit(124)
            return
        if a.command == "ack":
            from .watch import job_dirs

            for job in job_dirs(a.owner):
                with owner_binding.access(job.parent, root_identity()):
                    acknowledge(job)
                print(f"acknowledged displayed events: {job.parent.name}/{job.name}")
            return
        if a.command == "owners":
            snapshot = status.Collector(JOBS).collect(include_quotas=False, storage=True)
            print(status_render.pressure(snapshot.pressure, snapshot.heavy))
            if snapshot.pressure.warning:
                print(f"WARNING: host overloaded: {snapshot.pressure.warning}; pause heavy work",
                      file=sys.stderr)
            for line in status_render.owners(snapshot):
                print(line)
            return
        if a.command == "peers":
            caller_job = os.environ.get("AGENT_BRIDGE_JOB")
            if worker and a.job and a.job != caller_job:
                raise RuntimeError("workers can list only their own siblings")
            value = caller_job if worker else a.job or caller_job
            if not value:
                raise RuntimeError("peers needs AGENT_BRIDGE_JOB or a <job> argument")
            job = resolve_job(value)
            snapshot = status.Collector(job.parent.parent).collect([job.parent.name], include_quotas=False)
            for line in status_render.peers(snapshot, caller_job):
                print(line)
            return
        if a.command == "result":
            job = resolve_job(a.job)
            with nullcontext() if worker else owner_binding.access(job.parent, root_identity()):
                # Snapshot completions before reading; a concurrently arriving turn stays pending.
                completion = max((end for end, event in event_lines(job)
                                  if event.get("kind") == "turn_completed"
                                  and event.get("purpose") != "compact"), default=0)
                print(result_text(job, a.all) if (job / "state.json").exists() else
                      retirement.archived_result(ARCHIVE, f"{job.parent.name}/{job.name}"))
                sys.stdout.flush()
                if completion and not worker:
                    acknowledge(job, completion)
            return
        job = resolve_job(a.job)
        if a.command == "input":
            with owner_binding.access(job.parent, root_identity()):
                backend = load_state(job)["backend"]
                control = opencode_input.control if backend == "opencode" else worker_input.control
                return control(job, a.id, a.decision, a.answer)
        if a.command in ROOT_COMMANDS or a.command == "compact":
            with owner_binding.guard(job.parent, root_identity()):
                pass
        if a.command in ("restore", "purge"):
            with owner_binding.access(job.parent, root_identity()):
                print(getattr(retirement, a.command)(job))
            return
        if (job / "state.json").exists() and load_state(job).get("retiredAt"):
            raise RuntimeError(f"job is retired; run agent-bridge restore {a.job} before {a.command}")
        job.mkdir(parents=True, exist_ok=True)
        state_path = job / "state.json"
        steer_path = None
        roots = None
        pass_env = None
        change_roots = a.command in ("resume", "steer") and bool(a.writable_root or a.remove_writable_root)
        if a.command == "steer":
            if (a.text is None) == (a.prompt_file is None):
                raise RuntimeError("steer takes exactly one of <text> or --prompt-file")
            text = a.text if a.text is not None else read_prompt(a.prompt_file)
            if not text.strip():
                raise RuntimeError("empty steer")
            before = (job / "live.jsonl").stat().st_size if (job / "live.jsonl").exists() else 0
            from .status import running

            with owner_binding.access(job.parent, root_identity()):
                with steer_lock(job):
                    state = load_state(job)
                    if state.get("retiredAt"):
                        raise RuntimeError(f"job is retired; run agent-bridge restore {a.job} first")
                    if not a.queue:
                        try:
                            runner_fd = lock_runner(job)
                        except RuntimeError:
                            pass  # The live runner owns delivery, including its final queue check.
                        if runner_fd is not None and running(load_state(job)):
                            os.close(runner_fd)
                            runner_fd = None
                    if a.gpu and not state.get("gpu") and runner_fd is None:
                        raise RuntimeError(
                            f"GPU access changes at launch. Wait for {a.job} to become idle, then "
                            f"retry steer --gpu or run agent-bridge resume {a.job} --gpu."
                        )
                    if change_roots:
                        if runner_fd is None:
                            raise RuntimeError(
                                f"Writable roots change at launch. Wait for {a.job} to become idle, "
                                "then retry."
                            )
                        roots = updated_writable_roots(state, a.writable_root, a.remove_writable_root)
                    if a.gpu or (roots is not None and state.get("gpu")):
                        gpu.launcher(state if roots is None else {**state, "writableRoots": roots})
                    if not a.gpu and (hint := gpu.resume_hint(state, a.job)):
                        print(hint, file=sys.stderr)
                        text = (f"[Bridge: If this task needs CUDA and /dev/dxg is missing, finish with "
                                f"'{gpu.REQUEST}' and the failed check. Root handles --gpu.]\n\n{text}")
                    if runner_fd is not None:
                        pass_env = configured_pass_env(state)
                    steer_path = make_steer(job, text)
                    if a.queue and state.get("backend") in {"opencode", "agy"}:
                        steer_path.with_suffix(".queue").touch(mode=0o600)
                    log(job, "root_steer", level="info", file=steer_path.name)
            if a.queue:
                print(f"queued: {steer_path}; deliver with agent-bridge resume {a.job}")
                return
            if runner_fd is None:
                print_input_receipt(a.job, job, before, "existing runner", steer_path)
                print(steer_path, flush=True)
                return follow(job, before, a.watch)
            a.detach, a.prompt_file = True, None
        if a.command in ("interrupt", "stop"):
            with owner_binding.access(job.parent, root_identity()):
                (job / a.command).touch()
            return
        if a.command in ROOT_COMMANDS or a.command == "compact":
            root_guard.enter_context(owner_binding.access(job.parent, root_identity(), start=True))
        if runner_fd is None:
            runner_fd = lock_runner(job)
        if state_path.exists() and load_state(job).get("retiredAt"):
            raise RuntimeError(f"job is retired; run agent-bridge restore {a.job} first")
        if a.command == "resolve-steer":
            with steer_lock(job):
                agy.resolve_steer(job, load_state(job), a.number, a.decision)
            os.close(runner_fd)
            runner_fd = None
            print(f"steer {a.number}: {a.decision}; worker remains idle")
            return
        resume = a.command in ("resume", "compact", "steer")
        if resume:
            state = load_state(job)
            if a.command == "resume" and change_roots:
                roots = updated_writable_roots(state, a.writable_root, a.remove_writable_root)
            if roots is not None:
                state["writableRoots"] = roots
            state.pop("runnerPid", None)
            if a.command in ("resume", "steer"):
                state["autoAnswers"] = 0
            compacting = a.command == "compact" or getattr(a, "compact", False)
            if compacting and state.get("activeTurnId"):
                raise RuntimeError("job has an active turn; stop it before compacting")
            module = BACKENDS[state["backend"]]
            switch = {key: getattr(a, key) for key in ("model", "effort") if getattr(a, key, None)}
            pending_switch = state.get("pendingSwitch")
            if pending_switch and not switch:
                raise RuntimeError("a prior compact switch was interrupted; run resume with the requested "
                                   "--model/--effort and choose --compact or --no-compact")
            state.pop("pendingSwitch", None)
            key = login.current(state["backend"]) if a.command == "resume" else None
            changed = key is not None and state.get("loginKey") not in (None, key)
            compact, acknowledged = getattr(a, "compact", False), getattr(a, "no_compact", False)
            require_choice(state, switch, compact, acknowledged, changed, a.job)
            if key is not None:
                state["loginKey"] = key
            if getattr(a, "compact", False):  # with --compact the switch waits for the compaction
                if switch:
                    state["pendingSwitch"] = {"model": switch.get("model"), "effort": switch.get("effort")}
            else:
                state.update(switch)
                if switch:
                    if "effort" in switch:
                        state.pop("effectiveEffort", None)
                    if "model" in switch:
                        state.pop("resolvedModel", None)
        else:
            if state_path.exists():
                raise RuntimeError("job exists; use resume")
            if a.sandbox == "read-only" and a.writable_root:
                raise RuntimeError("--writable-root requires workspace-write")
            cwd = str(Path(a.cwd).expanduser().resolve())
            roots = list(
                dict.fromkeys([cwd, *[str(Path(x).expanduser().resolve()) for x in (a.writable_root or [])]])
            )
            state = {
                "version": 1,
                "backend": a.backend,
                "title": a.title,
                "cwd": cwd,
                "account": agy.agy_auth.current()
                if a.backend == "agy"
                else codex.active_account()
                if a.backend == "codex"
                else "",
                "model": a.model,
                "effort": a.effort,
                "sandbox": a.sandbox,
                "writableRoots": roots,
                "activeTurnId": None,
                "loginKey": login.current(a.backend),
                "parent": root_identity(),
            }
            if a.backend == "codex":
                state.update(
                    threadId="",
                    config={},
                )
                for key, _, value in (z.partition("=") for z in a.config or []):
                    try:
                        state["config"][key] = json.loads(value)
                    except json.JSONDecodeError:
                        state["config"][key] = value
            if a.backend == "agy":
                state.update(conversationId="", allow=a.allow or [], deny=a.deny or [])
            if a.backend == "claude":
                state.update(sessionId="")
            if a.backend == "opencode":
                state.update(sessionId="")
            (job / "steer").mkdir(exist_ok=True)
            (job / "inbox").mkdir(exist_ok=True)
        if a.command in {"start", "resume"}:
            if a.allow or a.deny:
                if state["backend"] == "opencode":
                    for action in ("allow", "deny"):
                        if (rules := getattr(a, action)) is not None:
                            opencode_input.rules(rules, action)
                            state[action] = rules
                elif state["backend"] != "agy" or a.command == "resume":
                    raise ValueError("--allow and --deny require OpenCode start or resume, or AGY start")
            if a.gpu is not None:
                state["gpu"] = a.gpu
            if state.get("gpu"):
                gpu.launcher(state)
            caps = job_caps(state)
            if a.memory:
                caps["memoryMax"] = a.memory
            if a.cpu:
                caps["cpuQuota"] = a.cpu
            resources.validate_caps(caps["memoryMax"], caps["cpuQuota"])
            state.update(caps)
        if a.command == "steer" and a.gpu:
            state["gpu"] = True
        if pass_env is None:
            pass_env = configured_pass_env(state)
        if pass_env:
            state["passEnv"] = pass_env
        else:
            state.pop("passEnv", None)
        if resume:
            prompt = read_prompt(a.prompt_file) if getattr(a, "prompt_file", None) else ""
            if a.command == "resume" and not prompt and not list((job / "steer").glob("[0-9]*.md")):
                prompt = "Continue."
        elif a.prompt_file:
            prompt = read_prompt(a.prompt_file)
            (job / "prompt.md").write_text(prompt + "\n", encoding="utf-8")
        else:
            prompt = read_prompt(job / "prompt.md")
        record_root_prompt = bool(prompt) and (
            a.command == "start" or (a.command == "resume" and bool(a.prompt_file))
        )
        save(state_path, state)
        if state.get("pendingSwitch"):
            log(job, "model_switch_pending", level="info",
                message=f"compacting before switching to {switch_text(state['pendingSwitch'])}")
        if a.command in {"start", "resume"}:
            configured = groups.settings(job.parent, [])["members"].get(job.name)
            group = getattr(a, "group", None) or (configured["group"] if configured else None)
            if group is not None:
                groups.assign(job, group, new_turn=True)
        backend = module if resume else BACKENDS[a.backend]
        extra, then = ({"compact": True}, None) if a.command == "compact" else ({}, None)
        if getattr(a, "compact", False):  # compact on the current model, then switch and deliver the prompt
            extra, then = {"compact": True}, (switch, prompt, record_root_prompt)
            prompt, record_root_prompt = "", False
        if a.command in {"start", "resume"} and a.gpu is None and (hint := gpu.resume_hint(state, a.job)):
            print(hint, file=sys.stderr)
        if a.command == "resume":
            count = len(list((job / "steer").glob("[0-9]*.md")))
            if getattr(a, "compact", False):
                target = switch_text(switch)
                action = f"switch to {target} and " if target else ""
                follow_up = (f"deliver {count} queued steer(s)" if count
                             else "continue the same native session")
                message = f"resume: compacting on the current model, then {action}{follow_up}"
            elif count:
                message = f"resume: delivering {count} queued steer(s)"
            else:
                message = "resume: continuing the same native session"
            print(message, flush=True)
        watching = getattr(a, "watch", None)
        if getattr(a, "detach", False) or watching:
            if a.command != "steer":
                before = (job / "live.jsonl").stat().st_size if (job / "live.jsonl").exists() else 0
            runner_log = job / "runner.log"
            log_offset = runner_log.stat().st_size if runner_log.exists() else 0
            pid = os.fork()
            if pid:
                os.close(runner_fd)
                runner_fd = None
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    try:
                        current = json.loads(state_path.read_text())
                        runner_pid = current.get("runnerPid")
                    except (OSError, json.JSONDecodeError):
                        runner_pid = None
                    started = runner_pid == pid and Path(f"/proc/{runner_pid}").exists()
                    try:
                        exited, exit_status = (0, 0) if started else os.waitpid(pid, os.WNOHANG)
                    except ChildProcessError:
                        exited = 0
                    if exited and not (os.WIFEXITED(exit_status) and os.WEXITSTATUS(exit_status) == 0):
                        code = os.waitstatus_to_exitcode(exit_status)
                        raise RuntimeError(f"detached runner exited before startup (exit {code})\n"
                                           f"{startup_tail(runner_log, log_offset)}")
                    if started or exited:
                        # The runner owns the job now. The parent's copy of the owner lock would
                        # otherwise block every steer, ack and watch on this owner while it follows.
                        root_guard.close()
                        print_input_receipt(a.job, job, before,
                                            "runner started" if started else "runner exited", steer_path)
                        print(steer_path or job, flush=True)
                        return follow(job, before, watching)
                    time.sleep(0.1)
                tail = startup_tail(runner_log, log_offset)
                raise RuntimeError(
                    f"detached runner did not start within 10 seconds; runner.log tail:\n{tail}"
                )
            os.setsid()
            null_fd = os.open(os.devnull, os.O_RDONLY)
            log_fd = os.open(job / "runner.log", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            os.dup2(null_fd, 0)  # release the caller's stdin pipe
            os.dup2(log_fd, 1)
            os.dup2(log_fd, 2)
            os.close(null_fd)
            os.close(log_fd)
            live_path = job / "live.jsonl"
            live_offset = live_path.stat().st_size if live_path.exists() else 0
            try:
                fd, runner_fd = runner_fd, None
                run_with_linger(
                    job, state, state_path, backend, prompt, resume, extra, fd,
                    root_prompt=record_root_prompt, then=then,
                )
            except Exception as exc:
                print(f"agent-bridge: {exc}", file=sys.stderr, flush=True)
                logged = False
                try:
                    with live_path.open("rb") as events:
                        events.seek(live_offset)
                        for line in events:
                            try:
                                event = json.loads(line)
                            except json.JSONDecodeError:
                                continue
                            if (
                                isinstance(event, dict)
                                and event.get("kind") == "error"
                                and event.get("message") == str(exc)
                            ):
                                logged = True
                                break
                except OSError:
                    pass
                if not logged:
                    log(job, "error", message=str(exc))
                os._exit(1)
            os._exit(0)
        print(job)
        fd, runner_fd = runner_fd, None
        run_with_linger(
            job, state, state_path, backend, prompt, resume, extra, fd,
            root_prompt=record_root_prompt, then=then,
        )
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        if runner_fd is not None:
            os.close(runner_fd)
        print(f"agent-bridge: {exc}", file=sys.stderr)
        raise SystemExit(1)
    finally:
        root_guard.close()


def follow(job, before, seconds):
    """--watch: after the detached start, stay until an urgent event, so the root backgrounds one command.

    Unacknowledged urgent events are replayed, including those before this launch."""
    owned = [f"{job.parent.name}/{job.name}"]
    if seconds is not None and not watch(owned, True, timeout=seconds, offsets={job: before}):
        raise SystemExit(124)


if __name__ == "__main__":
    main()
