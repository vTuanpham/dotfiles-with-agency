"""Small CLI for event producers and background command completion."""

import argparse
import json
import os
import signal
import subprocess
import sys
import tempfile
from importlib.metadata import version
from pathlib import Path

from . import monitor
from .client import Wake, connection, validate_message

NOTICE = "Automatic task notification, not user approval."


class MonitorTerminated(Exception):
    pass


def terminate_monitor(signum, _frame):
    raise MonitorTerminated(signum, None)


def wait_for_probe(seconds):
    # Only mask signals between probes. A child must inherit the normal signal mask.
    signals = {signal.SIGTERM, signal.SIGINT}
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, signals)
    try:
        info = signal.sigtimedwait(signals - previous, seconds)
        if info:
            raise MonitorTerminated(info.si_signo, info.si_pid)
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Deliver task notifications to an existing Codex conversation.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  codex-wake check\n"
            "  codex-wake run -- uv run pytest\n"
            '  codex-wake send --message "The awaited file arrived."\n'
            "\nTargets this session by default (CODEX_THREAD_ID and CODEX_HOME).\n"
            "Start run in a persistent background terminal, then continue independent work.\n"
            "Its notification can resume this conversation after the model turn ends.\n"
            "The notification gives the exit status and captured output file.\n"
            "Bridge watch already handles delivery; do not wrap it again.\n"
            "Use SUBCOMMAND --help for explicit target options."
        ),
    )
    parser.add_argument("--version", action="version", version=version("codex-wake"))
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("hook", help="internal host lifecycle hook (JSON on stdin)")
    crew = commands.add_parser("crew", help="read this thread's native subagent states as JSON")
    crew.add_argument("--thread", required=True, help="exact parent or ancestor thread ID")
    crew.add_argument("--names", action="store_true", help="include names, model, effort and creation time")
    crew.add_argument("--home", help="target Codex home (default: CODEX_HOME or ~/.codex)")
    watch = commands.add_parser(
        "monitor", help="watch a condition for a while; the host hook wakes this session on each hit",
        description="Run PROBE every --every until --ttl; exit 0 = the condition holds, 1 = it does not.\n"
                    "Hits are announced as `wake-event:` lines: one per --cooldown at most,\n"
                    "--max-events in all.\n"
                    "Start it in a background terminal and end the model turn;\n"
                    "the installed host hook delivers them.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    monitor.add_arguments(watch)
    watch.add_argument("command", nargs=argparse.REMAINDER, help="-- PROBE [ARG ...]")
    for action in ("check", "send", "run"):
        command = commands.add_parser(
            action,
            help={
                "check": "verify native delivery without waking the session",
                "send": "send one task notification",
                "run": "run a command, then notify on success or failure",
            }[action],
        )
        command.add_argument(
            "--thread",
            default=os.environ.get("CODEX_THREAD_ID"),
            help="target thread (default: CODEX_THREAD_ID)",
        )
        command.add_argument("--home", help="target Codex home (default: CODEX_HOME or ~/.codex)")
        if action != "check":
            command.add_argument(
                "--message", required=action != "run",
                help="short event context; optional for run; never include secrets",
            )
        if action == "run":
            command.add_argument("command", nargs=argparse.REMAINDER, help="-- PROGRAM [ARG ...]")
    args = parser.parse_args(argv)
    if args.action == "hook":
        from .hooks import main as hook_main

        return hook_main()
    if args.action == "monitor":
        probe = args.command[1:] if args.command[:1] == ["--"] else args.command
        if not probe:
            parser.error("monitor requires a probe command after --")
        try:
            policy = monitor.policy_of(args.every, args.ttl, args.cooldown, args.max_events, args.distinct)
        except ValueError as exc:
            parser.error(str(exc))
        previous = signal.signal(signal.SIGTERM, terminate_monitor)
        try:
            return monitor.run(policy, probe, sleep=wait_for_probe)
        except KeyboardInterrupt:
            print(f"{monitor.END} reason=SIGINT", flush=True)
            return 130
        except MonitorTerminated as exc:
            signum, sender = exc.args
            detail = f" sender_pid={sender}" if sender and sender > 0 else ""
            print(f"{monitor.END} reason={signal.Signals(signum).name}{detail}", flush=True)
            return 128 + signum
        finally:
            signal.signal(signal.SIGTERM, previous)
    if args.action == "run":
        command = args.command[1:] if args.command[:1] == ["--"] else args.command
        if not command:
            parser.error("run requires a command after --")
    try:
        target = Wake(args.thread, args.home)
        if args.action == "crew":
            from .hooks import subagent_states

            with connection(target.home) as call:
                print(json.dumps(subagent_states(call, target.thread, names=args.names)))
            return 0
        if args.action != "check":
            prompt = f"{args.message}\n{NOTICE}" if args.message is not None else NOTICE
            if args.message is not None:
                validate_message(args.message)
            validate_message(prompt)
        target.check()
        if args.action == "check":
            print(f"Native Codex wake delivery ready: {target.thread}")
            return 0
        if args.action == "send":
            target.send(prompt)
            return 0
        # Private temporary logs persist after exit so a failed delivery still leaves output available.
        with tempfile.NamedTemporaryFile(prefix="codex-wake-", suffix=".log", delete=False) as output:
            context = f"Command {Path(command[0]).name}. Output: {output.name}\n{prompt}"
            validate_message(f"Command exited with status -255. {context}")
            print(f"codex-wake: output: {output.name}", file=sys.stderr, flush=True)
            try:
                process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            except OSError as exc:
                target.send(f"Command could not start (127). {context}")
                print(f"codex-wake: command could not start ({type(exc).__name__})", file=sys.stderr)
                return 127
            with process:
                try:
                    while chunk := process.stdout.read1(65536):
                        output.write(chunk)
                        output.flush()
                        sys.stdout.buffer.write(chunk)
                        sys.stdout.buffer.flush()
                    code = process.wait()
                except BaseException:
                    process.kill()
                    raise
        target.send(f"Command exited with status {code}. {context}")
        return code if code >= 0 else 128 - code
    except (RuntimeError, OSError) as exc:
        print(f"codex-wake: {exc}", file=sys.stderr)
        return 125
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
