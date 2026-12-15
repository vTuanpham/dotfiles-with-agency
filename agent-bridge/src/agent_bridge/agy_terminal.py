"""Register interactive AGY launches and resolve the conversation they actually hold."""

import os
import re
import secrets
import shutil
import stat
import uuid
from pathlib import Path

from . import core
from .message_store import directory, process_start, read

# shortcut: read AGY's startup announcement until its CLI publishes a listener address.
LISTENER = re.compile(r"Language server listening on random port at ([1-9][0-9]{0,4}) for HTTP$")


def native_home():
    return Path.home() / ".gemini/antigravity-cli"


def launch(binary, args):
    if os.environ.get(core.WORKER_FLAG) or not os.isatty(0) or not os.isatty(1):
        raise ValueError("AGY registration requires an interactive root terminal")
    binary = shutil.which(binary)
    if not binary:
        raise RuntimeError("Native agy CLI is unavailable")
    args = list(args)
    log = None
    for i, arg in enumerate(args):
        if arg == "--":
            break
        if arg.startswith("--log-file="):
            log = arg.partition("=")[2]
        elif arg == "--log-file" and i + 1 < len(args):
            log = args[i + 1]
    pid = os.getpid()
    token = secrets.token_hex(32)
    folder = directory("agy:terminal-launches")
    for path in folder.glob("*.json"):
        try:
            if process_start(int(path.stem)) == read(path)["start"]:
                continue
        except (OSError, ValueError, KeyError):
            pass
        path.unlink(missing_ok=True)
    core.atomic_save(folder / f"{pid}.json", {
        "start": process_start(pid), "log": str(Path(log).resolve()) if log else None,
        "cwd": os.getcwd(), "token": token,
    })
    os.execve(binary, [binary, *args], {**os.environ, "ANTIGRAVITY_SERVER_CSRF_TOKEN": token})


def held_conversations():
    # AGY locks the presence file for the open conversation, even before a model turn.
    locks = {}
    try:
        rows = Path("/proc/locks").read_text().splitlines()
    except OSError:
        return
    for line in rows:
        fields = line.split()
        if fields[1:4] == ["FLOCK", "ADVISORY", "WRITE"]:
            major, minor, inode = fields[5].split(":")
            locks[int(major, 16), int(minor, 16), int(inode)] = int(fields[4])
    for path in (native_home() / "presence").glob("*.lock"):
        try:
            if str(uuid.UUID(path.stem)) != path.stem:
                continue
            info = path.lstat()
        except (OSError, ValueError):
            continue
        if stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid():
            key = os.major(info.st_dev), os.minor(info.st_dev), info.st_ino
            if key in locks:
                yield path.stem, locks[key]


def binding(pid):
    folder = directory("agy:terminal-launches")
    record = read(folder / f"{pid}.json")
    if record["start"] != process_start(pid):
        return None
    path = record["log"]
    if path is None:
        paths = set()
        logs = (native_home() / "log").resolve()
        for handle in Path(f"/proc/{pid}/fd").iterdir():
            try:
                candidate = handle.readlink()
            except FileNotFoundError:
                continue  # process closed this descriptor while we listed it
            if candidate.parent == logs and candidate.name.startswith("cli-") and candidate.suffix == ".log":
                paths.add(candidate)
        if len(paths) != 1:
            return None
        path = paths.pop()
    # Read only this launch's startup header. Never extract a credential from the log.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, encoding="utf-8", errors="replace") as log:
        info = os.fstat(log.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            return None
        lines = log.read(65536).splitlines()
    started = f"Starting language server process with pid {pid}"
    startup = next((i for i, line in enumerate(lines) if line.endswith(started)), None)
    if startup is None:
        return None
    for line in lines[startup + 1:]:
        if match := LISTENER.search(line):
            return {
                "cwd": record["cwd"],
                "environment": {"ANTIGRAVITY_LS_ADDRESS": f"127.0.0.1:{match[1]}",
                                "ANTIGRAVITY_CSRF_TOKEN": record["token"]},
            }
    return None


def connections(session=None):
    for conversation, pid in held_conversations():
        if session is not None and conversation != session:
            continue
        try:
            found = binding(pid)
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if found is not None:
            yield "agy:" + conversation, found
