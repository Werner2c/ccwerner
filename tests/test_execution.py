from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path

import pytest

from ccwerner.core.execution import run_python_code, run_shell_command
from ccwerner.core.jobs import JobManager, _failure_code

_TREE_SPAWN_CODE = """\
import os
import subprocess
import sys
import time
from pathlib import Path

child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
Path("spawned-pids.txt").write_text(f"{os.getpid()}\\n{child.pid}\\n", encoding="utf-8")
time.sleep(60)
"""


def _pid_alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        kernel32.CloseHandle(handle)
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _read_pids(path: Path) -> list[int]:
    return [int(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


async def _wait_for_file(path: Path, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not path.is_file():
        if time.monotonic() > deadline:
            raise AssertionError(f"Timed out waiting for {path}")
        await asyncio.sleep(0.05)


async def _wait_for_pids_to_exit(pids: list[int], timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while any(_pid_alive(pid) for pid in pids):
        if time.monotonic() > deadline:
            raise AssertionError(f"Child processes are still alive: {pids}")
        await asyncio.sleep(0.05)


def _write_helper(workspace: Path) -> Path:
    helper = workspace / "spawn_tree.py"
    helper.write_text(_TREE_SPAWN_CODE, encoding="utf-8")
    return helper


def _ps_call(executable: str, *args: str) -> str:
    quoted = " ".join("'" + str(value).replace("'", "''") + "'" for value in (executable, *args))
    return f"& {quoted}"


async def test_shell_timeout_terminates_descendant_tree(tmp_path: Path) -> None:
    helper = _write_helper(tmp_path)
    command = _ps_call(sys.executable, str(helper))
    started = time.monotonic()
    result = await run_shell_command(tmp_path, command, timeout_s=2.0)
    elapsed = time.monotonic() - started
    assert result["timed_out"] is True
    assert result["ok"] is False and result["error_code"] == "TIMEOUT"
    assert "job_id" in result
    assert elapsed < 9.0
    pids = _read_pids(tmp_path / "spawned-pids.txt")
    assert len(pids) == 2
    await _wait_for_pids_to_exit(pids)


async def test_shell_cancel_terminates_descendant_tree(tmp_path: Path) -> None:
    helper = _write_helper(tmp_path)
    command = _ps_call(sys.executable, str(helper))
    task = asyncio.create_task(run_shell_command(tmp_path, command, timeout_s=60.0))
    pids_file = tmp_path / "spawned-pids.txt"
    try:
        await _wait_for_file(pids_file)
        assert not task.done()
        pids = _read_pids(pids_file)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert len(pids) == 2
        await _wait_for_pids_to_exit(pids)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def test_python_execute_timeout_terminates_descendant_tree(tmp_path: Path) -> None:
    started = time.monotonic()
    result = await run_python_code(tmp_path, _TREE_SPAWN_CODE, timeout_s=2.0)
    elapsed = time.monotonic() - started
    assert result["timed_out"] is True
    assert elapsed < 9.0
    pids = _read_pids(tmp_path / "spawned-pids.txt")
    assert len(pids) == 2
    await _wait_for_pids_to_exit(pids)


async def test_shell_command_normal_completion_still_returns_output(tmp_path: Path) -> None:
    command = _ps_call(sys.executable, "-c", "print('normal-output')")
    result = await run_shell_command(tmp_path, command, timeout_s=10.0)
    assert result["timed_out"] is False
    assert result["exit_code"] == 0
    assert result["ok"] is True and result["error_code"] is None
    assert "normal-output" in result["stdout"]


async def test_structured_command_errors(tmp_path: Path) -> None:
    missing = await run_shell_command(
        tmp_path, _ps_call("ccwerner-command-that-does-not-exist-xyz"), timeout_s=10
    )
    assert missing["ok"] is False
    assert missing["error_code"] == "COMMAND_NOT_FOUND"
    assert missing["exit_code"] != 0
    assert missing["retryable"] is True
    assert "python_execute" in missing["hint"]
    raised = await run_python_code(tmp_path, "raise RuntimeError('boom-unique')", timeout_s=10)
    assert raised["ok"] is False and raised["exit_code"] != 0
    assert raised["error_code"] == "NONZERO_EXIT"
    assert "boom-unique" in raised["stderr"]
    assert raised["hint"]
    # Windows Store alias / cmd missing-command output is classified, not left
    # as an unexplained nonzero exit.
    code, message, hint, retryable = _failure_code(9009, "", "")
    assert (code, retryable) == ("COMMAND_NOT_FOUND", True)
    assert "python_execute" in hint and message
    assert _failure_code(1, "", "Access is denied")[0] == "ACCESS_DENIED"
    assert _failure_code(1, "", "Cannot find path 'F:\\missing' because it does not exist")[0] == "FILE_NOT_FOUND"


async def test_foreground_timeout_promotes_and_job_output_kill(tmp_path: Path) -> None:
    manager = JobManager()
    try:
        code = (
            "import sys,time\n"
            "print('promoted-start', flush=True)\n"
            "time.sleep(60)\n"
        )
        job = await manager.start_python(tmp_path, code, timeout_ms=300)
        result = await manager.wait_foreground(job, timeout_ms=300, promote=True)
        assert result["timed_out"] is True and result["error_code"] == "TIMEOUT"
        assert result["ok"] is False and result["status"] == "running"
        assert result["job_id"] == job.id and job.process.returncode is None
        assert "job_output" in result["hint"]
        page = manager.output(job.id, offset=0, max_chars=8)
        assert page and page["ok"] is True and page["status"] == "running"
        assert len(page["output"]) <= 8
        rest = manager.output(job.id, offset=page["next_offset"], max_chars=500)
        assert rest and "promoted-start"[:len(page["output"])] in page["output"]
        assert "promoted-start"[len(page["output"]):] in rest["output"]
        assert "job_id" in rest
        killed = await manager.kill(job.id)
        assert killed and killed["ok"] is False
        assert killed["status"] == "cancelled" and killed["error_code"] == "CANCELLED"
        assert job.done.is_set()
        final = manager.output(job.id)
        assert final and final["done"] is True and final["status"] == "cancelled"
        assert manager.output("job-missing") is None
    finally:
        await manager.shutdown()


async def test_background_command_completes_and_pages_output(tmp_path: Path) -> None:
    manager = JobManager()
    try:
        job = await manager.start_python(tmp_path, "print('abcdefghij')", timeout_ms=5000)
        started = job.result()
        assert started["ok"] is True and started["status"] == "running"
        await asyncio.wait_for(job.done.wait(), timeout=10)
        done = job.result()
        assert done["ok"] is True and done["status"] == "done" and done["exit_code"] == 0
        full = manager.output(job.id, max_chars=5000)["output"]
        assert "abcdefghij" in full
        first = manager.output(job.id, offset=0, max_chars=4)
        second = manager.output(job.id, offset=first["next_offset"], max_chars=4)
        assert first["output"] == full[:4]
        assert second["output"] == full[4:8]
    finally:
        await manager.shutdown()
