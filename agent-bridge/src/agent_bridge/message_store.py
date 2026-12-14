"""Private native messaging connection bindings; never public configuration."""

import hashlib
import json
import os
import stat
from pathlib import Path

from . import core
from .messages import address


def process_start(pid):
    """Linux process birth ticks distinguish a live terminal from a reused PID."""
    if type(pid) is not int or pid < 1:
        raise ValueError("Invalid terminal PID")
    path = Path(f"/proc/{pid}")
    if path.stat().st_uid != os.getuid():
        raise ValueError("Terminal belongs to another user")
    fields = (path / "stat").read_text().rsplit(")", 1)[1].split()
    if fields[0] == "Z":
        raise ProcessLookupError("Terminal exited")
    return fields[19]


def directory(target):
    address(target)
    root = core.HOME / "messages"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    for path in (root, root / hashlib.sha256(target.encode()).hexdigest()):
        path.mkdir(mode=0o700, exist_ok=True)
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise ValueError("Bridge message storage must be private and owned by this user")
    return path


def read(path, *, private=True):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd) as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) & (0o077 if private else 0o022)
            or info.st_size > 65536
        ):
            raise ValueError("Unsafe native message connection file")
        data = json.load(stream)
    if not isinstance(data, dict):
        raise ValueError("Invalid native message connection file")
    return data
