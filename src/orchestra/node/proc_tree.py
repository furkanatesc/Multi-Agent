"""Start, interrupt and kill an agent CLI process with its whole tree.

Windows: the child starts with ``CREATE_NEW_PROCESS_GROUP`` and is put into a
Job Object with ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` (ctypes, no extra
dependency). Every process it starts afterwards is in the job too, orphans
included, so ``kill`` (``TerminateJobObject``) and ``close`` (closing the last
job handle, also when the node itself dies) end the whole tree. An interrupt
is ``CTRL_BREAK_EVENT`` to the process group. If the job cannot be created
or assigned, a warning ``orchestra.job_unavailable`` (error class name only)
is logged and ``taskkill /T /F /PID`` (absolute ``%SystemRoot%\\System32``
path, list argv) is the fallback.

POSIX: the child starts a new session; an interrupt is SIGINT to its process
group, a kill SIGKILL to the group (which also reaches orphans that stayed in
it).
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from collections.abc import Mapping, Sequence
from typing import Any

from src.core.logging import logger

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9

    class _IoCounters(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_ulonglong),
            ("WriteOperationCount", ctypes.c_ulonglong),
            ("OtherOperationCount", ctypes.c_ulonglong),
            ("ReadTransferCount", ctypes.c_ulonglong),
            ("WriteTransferCount", ctypes.c_ulonglong),
            ("OtherTransferCount", ctypes.c_ulonglong),
        ]

    class _BasicLimits(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BasicLimits),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    _kernel32.SetInformationJobObject.restype = wintypes.BOOL
    _kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    _kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    _kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _kernel32.TerminateJobObject.restype = wintypes.BOOL
    _kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    def _new_job(process_handle: int) -> int | None:
        job = _kernel32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = _ExtendedLimits()
        info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = _kernel32.SetInformationJobObject(
            job,
            _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
            ctypes.byref(info),
            ctypes.sizeof(info),
        ) and _kernel32.AssignProcessToJobObject(job, process_handle)
        if not ok:
            _kernel32.CloseHandle(job)
            return None
        return int(job)


def _taskkill() -> str:
    root = os.environ.get("SystemRoot") or os.environ.get("SYSTEMROOT") or r"C:\Windows"
    return os.path.join(root, "System32", "taskkill.exe")


class ProcessTree:
    """One agent process and everything it starts. Never raises from
    ``interrupt``, ``kill`` or ``close``."""

    def __init__(
        self,
        argv: Sequence[str],
        *,
        cwd: str,
        env: Mapping[str, str],
    ) -> None:
        kwargs: dict[str, Any]
        if sys.platform == "win32":
            kwargs = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
        else:
            kwargs = {"start_new_session": True}
        self.proc: subprocess.Popen[bytes] = subprocess.Popen(
            list(argv),
            cwd=cwd,
            env=dict(env),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            **kwargs,
        )
        self._job: int | None = None
        if sys.platform == "win32":
            handle = getattr(self.proc, "_handle", None)
            error = "NoProcessHandle"
            if handle is not None:
                try:
                    self._job = _new_job(int(handle))
                    error = "JobRefused"
                except Exception as exc:  # noqa: BLE001 - class name only
                    error = type(exc).__name__
            if self._job is None:
                logger.warning("orchestra.job_unavailable", error=error)

    @property
    def has_job(self) -> bool:
        return self._job is not None

    def interrupt(self) -> None:
        if self.proc.poll() is not None:
            return
        try:
            if sys.platform == "win32":
                os.kill(self.proc.pid, signal.CTRL_BREAK_EVENT)
            else:
                os.killpg(self.proc.pid, signal.SIGINT)
        except OSError:
            pass  # gone already, or no console for the event: kill follows

    def kill(self) -> None:
        """Kill the process and every process of its tree (orphans too)."""
        try:
            if sys.platform == "win32":
                if self._job is not None:
                    _kernel32.TerminateJobObject(self._job, 1)
                else:
                    subprocess.run(
                        [_taskkill(), "/T", "/F", "/PID", str(self.proc.pid)],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=30,
                        check=False,
                    )
            else:
                os.killpg(self.proc.pid, signal.SIGKILL)
        except (OSError, subprocess.SubprocessError):
            pass
        try:
            self.proc.kill()
        except OSError:
            pass

    def close(self) -> None:
        """End whatever is left of the tree and release the job."""
        self.kill()
        if sys.platform == "win32" and self._job is not None:
            _kernel32.CloseHandle(self._job)
            self._job = None
