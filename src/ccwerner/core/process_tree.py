from __future__ import annotations

import asyncio
import logging
import os
import signal
import subprocess
from typing import Any

log = logging.getLogger(__name__)

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

if os.name == "nt":
    import ctypes
    import shutil
    from ctypes import wintypes

    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9

    class _IoCounters(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_ulonglong),
            ("WriteOperationCount", ctypes.c_ulonglong),
            ("OtherOperationCount", ctypes.c_ulonglong),
            ("ReadTransferCount", ctypes.c_ulonglong),
            ("WriteTransferCount", ctypes.c_ulonglong),
            ("OtherTransferCount", ctypes.c_ulonglong),
        ]

    class _JobObjectBasicLimitInformation(ctypes.Structure):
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

    class _JobObjectExtendedLimitInformation(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _JobObjectBasicLimitInformation),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    _kernel32.SetInformationJobObject.restype = wintypes.BOOL
    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    _kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel32.TerminateJobObject.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL

    def _attach_windows_job(process_id: int) -> int | None:
        job = _kernel32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = _JobObjectExtendedLimitInformation()
        info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        configured = _kernel32.SetInformationJobObject(
            job,
            _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not configured:
            _kernel32.CloseHandle(job)
            return None
        # PROCESS_SET_QUOTA | PROCESS_TERMINATE | PROCESS_QUERY_INFORMATION
        process_handle = _kernel32.OpenProcess(0x0100 | 0x0001 | 0x0400, False, process_id)
        if not process_handle:
            _kernel32.CloseHandle(job)
            return None
        assigned = _kernel32.AssignProcessToJobObject(job, process_handle)
        _kernel32.CloseHandle(process_handle)
        if not assigned:
            _kernel32.CloseHandle(job)
            return None
        return int(job)

    def _taskkill_tree(process_id: int) -> None:
        executable = shutil.which("taskkill") or "taskkill"
        try:
            subprocess.run(
                [executable, "/PID", str(process_id), "/T", "/F"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=_CREATE_NO_WINDOW,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            log.debug("taskkill could not terminate process tree %s: %s", process_id, exc)


class ProcessTree:
    """Terminate a command together with every child it spawned.

    On Windows the process is attached to a Job Object with
    KILL_ON_JOB_CLOSE, so terminating the job covers cmd.exe wrappers and
    nested interpreters. If a job cannot be attached, taskkill /T is used as a
    fallback. On POSIX, commands start in a new session and the process group
    is killed.
    """

    def __init__(self, process: Any):
        self._process = process
        self._windows_job: int | None = None
        if os.name == "nt":
            try:
                self._windows_job = _attach_windows_job(process.pid)
            except Exception as exc:  # noqa: BLE001 - fall back to taskkill
                log.debug("Could not attach process %s to a job object: %s", process.pid, exc)

    async def terminate(self) -> None:
        if os.name == "nt":
            terminated = False
            if self._windows_job is not None:
                try:
                    terminated = bool(
                        _kernel32.TerminateJobObject(self._windows_job, 1)
                    )
                except Exception as exc:  # noqa: BLE001 - fall through to taskkill
                    log.debug("Could not terminate job for process %s: %s", self._process.pid, exc)
            if not terminated:
                await asyncio.to_thread(_taskkill_tree, self._process.pid)
                self._kill_direct_process()
            return
        try:
            os.killpg(self._process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            self._kill_direct_process()

    def _kill_direct_process(self) -> None:
        try:
            self._process.kill()
        except (ProcessLookupError, OSError):
            pass

    def close(self) -> None:
        if self._windows_job is not None:
            try:
                _kernel32.CloseHandle(self._windows_job)
            finally:
                self._windows_job = None
