from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path

import pytest

from ccwerner.core.execution import run_python_code, run_shell_command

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


async def test_shell_timeout_terminates_descendant_tree(tmp_path: Path) -> None:
    helper = _write_helper(tmp_path)
    command = f'"{sys.executable}" "{helper}"'
    started = time.monotonic()
    result = await run_shell_command(tmp_path, command, timeout_s=2.0)
    elapsed = time.monotonic() - started
    assert result["timed_out"] is True
    assert elapsed < 9.0
    pids = _read_pids(tmp_path / "spawned-pids.txt")
    assert len(pids) == 2
    await _wait_for_pids_to_exit(pids)


async def test_shell_cancel_terminates_descendant_tree(tmp_path: Path) -> None:
    helper = _write_helper(tmp_path)
    command = f'"{sys.executable}" "{helper}"'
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
    command = f'"{sys.executable}" -c "print(\'normal-output\')"'
    result = await run_shell_command(tmp_path, command, timeout_s=10.0)
    assert result["timed_out"] is False
    assert result["exit_code"] == 0
    assert "normal-output" in result["stdout"]
