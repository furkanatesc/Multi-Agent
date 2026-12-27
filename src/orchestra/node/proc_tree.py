"""Start, interrupt and kill an agent CLI process with its whole tree.

Windows: the child starts with ``CREATE_NEW_PROCESS_GROUP``; an interrupt is
``CTRL_BREAK_EVENT`` to that group; a kill is ``taskkill /T /F /PID`` (from
``%SystemRoot%\\System32``, list argv). POSIX: the child starts a new session;
an interrupt is SIGINT to its process group, a kill SIGKILL to it.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from typing import Any


def spawn_kwargs() -> dict[str, Any]:
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def interrupt(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    try:
        if sys.platform == "win32":
            os.kill(proc.pid, signal.CTRL_BREAK_EVENT)
        else:
            os.killpg(proc.pid, signal.SIGINT)
    except OSError:
        pass  # gone already, or no console to send the event: kill follows


def _taskkill() -> str:
    root = os.environ.get("SystemRoot") or os.environ.get("SYSTEMROOT") or r"C:\Windows"
    return os.path.join(root, "System32", "taskkill.exe")


def kill_tree(proc: subprocess.Popen[bytes]) -> None:
    """Kill `proc` and every process it started (best effort, never raises)."""
    try:
        if sys.platform == "win32":
            subprocess.run(
                [_taskkill(), "/T", "/F", "/PID", str(proc.pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=30,
                check=False,
            )
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill()
    except OSError:
        pass
