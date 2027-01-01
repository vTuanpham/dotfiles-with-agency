"""Opt-in exposure of the WSL CUDA device through the worker's existing sandbox."""

import os
from pathlib import Path

BACKENDS = {"codex", "claude", "opencode"}
REQUEST = "URGENT: GPU access"
DEVICE = Path("/dev/dxg")
SOURCE = Path(__file__).resolve().with_name("gpu-bin") / "bwrap"
LAUNCHER = Path.home() / ".local/libexec/agent-bridge-gpu/bwrap"
SYSTEM_TOOLS = (Path("/usr/bin/bwrap"), Path("/usr/bin/python3"))


def requested(text):
    return isinstance(text, str) and text.lstrip().casefold().startswith(REQUEST.casefold())


def resume_hint(state, job):
    if (state.get("backend") in BACKENDS and state.get("sandbox") == "workspace-write"
            and not state.get("gpu") and DEVICE.is_char_device()):
        return (f"For WSL CUDA, run `agent-bridge resume {job} --gpu` when idle. "
                "This grants /dev/dxg inside the existing sandbox.")
    return None


def launcher(state):
    if state["sandbox"] != "workspace-write":
        raise RuntimeError("--gpu requires workspace-write")
    if state["backend"] not in BACKENDS:
        raise RuntimeError(f"--gpu is unavailable for {state['backend']}. Its sandbox manages devices.")
    if not DEVICE.is_char_device():
        raise RuntimeError("--gpu needs /dev/dxg visible to the Bridge launcher. "
                           "Check the WSL host and the coordinator's own sandbox permissions.")
    if (LAUNCHER.is_symlink() or not LAUNCHER.is_file() or not os.access(LAUNCHER, os.X_OK)
            or LAUNCHER.read_bytes() != SOURCE.read_bytes()):
        raise RuntimeError("missing or changed GPU launcher. Check ./install.sh --apply bridge-gpu")
    for program in SYSTEM_TOOLS:
        if not program.is_file() or not os.access(program, os.X_OK):
            raise RuntimeError(f"--gpu requires executable {program}")
    writable = [state["cwd"], *state["writableRoots"], "/tmp", os.environ.get("TMPDIR") or "/tmp"]
    if any(LAUNCHER.resolve().is_relative_to(Path(root).resolve()) for root in writable):
        raise RuntimeError("--gpu requires the Bridge launcher outside worker-writable directories")
    return LAUNCHER
