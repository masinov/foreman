"""A child's whole process tree on Windows: a job object.

POSIX gives a child a process group, and one signal reaches the group. Windows
has no such signal. A job object does the same work: the child is put in a
job, every process it starts joins the job, and ending the job ends them all.
The job is made with ``KILL_ON_JOB_CLOSE``, so the tree also ends when this
process dies without warning, because its handle to the job closes with it.
That is what the group guard does on Linux (``process._start_group_guard``).

What this cannot do: a process the child starts in the moment between its own
start and its joining the job stays outside it. The harness starts nothing
that quickly.

``ctypes.WinDLL`` exists on Windows alone; nothing here is touched at import.
"""

from __future__ import annotations

import os
import signal
import subprocess
from typing import Any

_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_PROCESS_TERMINATE = 0x0001
_PROCESS_SET_QUOTA = 0x0100

#: ``subprocess.CREATE_NEW_PROCESS_GROUP``: the child takes Ctrl-Break from
#: ``interrupt`` and not the Ctrl-C a person presses at the worker's console,
#: which is the worker's to handle.
CREATE_NEW_PROCESS_GROUP = 0x00000200


def _kernel32() -> Any:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    kernel32.SetInformationJobObject.restype = wintypes.BOOL
    kernel32.SetInformationJobObject.argtypes = (
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
    )  # fmt: skip
    kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    kernel32.TerminateJobObject.restype = wintypes.BOOL
    kernel32.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    return kernel32


def _kill_on_close_limits() -> Any:
    import ctypes
    from ctypes import wintypes

    class BasicLimits(ctypes.Structure):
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

    class IoCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
        )]  # fmt: skip

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", BasicLimits),
            ("IoInfo", IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    limits = ExtendedLimits()
    limits.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    return limits


class Job:
    """One child's job object. ``terminate`` ends every process in it."""

    def __init__(self, kernel32: Any, handle: Any) -> None:
        self._kernel32 = kernel32
        self._handle = handle

    def terminate(self) -> bool:
        """End every process of the job now. False when the job is closed or the call failed."""

        if self._handle is None:
            return False
        return bool(self._kernel32.TerminateJobObject(self._handle, 1))

    def close(self) -> None:
        """End what is left in the job and let go of it."""

        handle, self._handle = self._handle, None
        if handle is not None:
            self._kernel32.TerminateJobObject(handle, 1)
            self._kernel32.CloseHandle(handle)


def job_for(proc: Any) -> Job | None:
    """Put a started child in a job of its own. ``None`` when Windows refuses."""

    import ctypes

    pid = getattr(proc, "pid", None)
    if not isinstance(pid, int) or pid <= 0:
        return None
    try:
        kernel32 = _kernel32()
        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return None
        limits = _kill_on_close_limits()
        process = kernel32.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, pid)
        try:
            ready = (
                process
                and kernel32.SetInformationJobObject(
                    job,
                    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                    ctypes.byref(limits),
                    ctypes.sizeof(limits),
                )
                and kernel32.AssignProcessToJobObject(job, process)
            )
        finally:
            if process:
                kernel32.CloseHandle(process)
        if not ready:
            kernel32.CloseHandle(job)
            return None
        return Job(kernel32, job)
    except (OSError, AttributeError):
        return None


def interrupt(proc: Any) -> bool:
    """Ask the child to stop: Ctrl-Break to its process group. False when it could not be sent."""

    pid = getattr(proc, "pid", None)
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, signal.CTRL_BREAK_EVENT)  # type: ignore[attr-defined]
    except (OSError, AttributeError, ValueError):
        return False
    return True


def kill_tree(proc: Any) -> bool:
    """End a child and what it started, for a child no job could be made for."""

    pid = getattr(proc, "pid", None)
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        done = subprocess.run(  # noqa: S603 - fixed argv
            ["taskkill", "/T", "/F", "/PID", str(pid)],  # noqa: S607
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0
