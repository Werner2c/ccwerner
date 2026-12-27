from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from ccwerner.extensions.errors import WorkerError

HostHandler = Callable[[str, dict[str, Any]], Awaitable[Any]]


class WorkerProcess:
    """Async host-side client for one plugin worker subprocess."""

    def __init__(
        self,
        package_dir: Path,
        host_handler: HostHandler,
        *,
        python_executable: str | None = None,
    ):
        self.package_dir = Path(package_dir)
        self.host_handler = host_handler
        self.python_executable = python_executable or sys.executable
        self._process: asyncio.subprocess.Process | None = None
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._next_id = 0
        self._write_lock = asyncio.Lock()
        self._reader_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._host_tasks: set[asyncio.Task[Any]] = set()
        self._stderr_tail = ""
        self._closed = False
        self._started = False

    @property
    def stderr_tail(self) -> str:
        return self._stderr_tail

    async def start(self, timeout: float = 15.0) -> dict[str, Any]:
        if self._started:
            raise WorkerError("Worker already started")
        env = os.environ.copy()
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        creationflags = 0
        if os.name == "nt":
            creationflags = getattr(asyncio.subprocess, "CREATE_NO_WINDOW", 0)
        if getattr(sys, "frozen", False):
            worker_command = [self.python_executable, "--plugin-worker", str(self.package_dir)]
        else:
            worker_command = [self.python_executable, "-m", "ccwerner.extensions.worker", str(self.package_dir)]
        try:
            self._process = await asyncio.create_subprocess_exec(
                *worker_command,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
                limit=8 * 1024 * 1024,
                creationflags=creationflags,
            )
        except OSError as exc:
            raise WorkerError(f"Could not start plugin worker: {exc}") from exc
        self._started = True
        self._reader_task = asyncio.create_task(self._reader_loop())
        self._stderr_task = asyncio.create_task(self._stderr_loop())
        result = await self.request("ping", {}, timeout=timeout)
        if not isinstance(result, dict) or not result.get("ok"):
            raise WorkerError("Plugin worker failed its startup handshake")
        return result

    async def request(self, method: str, params: dict[str, Any], *, timeout: float = 120.0) -> Any:
        if self._closed or self._process is None or self._process.returncode is not None:
            raise WorkerError(self._failure_message("Plugin worker is not running"))
        self._next_id += 1
        request_id = self._next_id
        loop = asyncio.get_running_loop()
        future: asyncio.Future[Any] = loop.create_future()
        self._pending[request_id] = future
        try:
            await self._write({"id": request_id, "method": method, "params": params})
            deadline = loop.time() + timeout
            while True:
                if future.done():
                    return future.result()
                remaining = deadline - loop.time()
                if remaining <= 0:
                    if self._host_tasks:
                        # A host capability (for example waiting for the GPU
                        # lease) is active. Its wait is not plugin inactivity.
                        deadline = loop.time() + timeout
                        continue
                    self._cancel_host_tasks()
                    raise WorkerError(f"Plugin worker timed out after {timeout:g}s")
                host_snapshot = set(self._host_tasks)
                done, _ = await asyncio.wait(
                    {future, *host_snapshot},
                    timeout=remaining,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if future in done:
                    return future.result()
                if any(task in done for task in host_snapshot):
                    # The capability finished or failed; give the worker a fresh
                    # window for its own post-processing.
                    deadline = loop.time() + timeout
                elif not done:
                    if self._host_tasks:
                        deadline = loop.time() + timeout
                    else:
                        raise WorkerError(f"Plugin worker timed out after {timeout:g}s")
        finally:
            self._pending.pop(request_id, None)

    async def _write(self, message: dict[str, Any]) -> None:
        if self._process is None or self._process.stdin is None:
            raise WorkerError("Plugin worker stdin is unavailable")
        # ASCII escapes keep plugin arguments intact even when a frozen worker
        # process gets a legacy Windows code page for stdio.
        line = json.dumps(message, ensure_ascii=True, separators=(",", ":")) + "\n"
        try:
            async with self._write_lock:
                self._process.stdin.write(line.encode("utf-8"))
                await self._process.stdin.drain()
        except (BrokenPipeError, ConnectionResetError, OSError) as exc:
            raise WorkerError(self._failure_message(f"Could not write to plugin worker: {exc}")) from exc

    async def _reader_loop(self) -> None:
        assert self._process is not None and self._process.stdout is not None
        stdout = self._process.stdout
        try:
            while True:
                line = await stdout.readline()
                if not line:
                    break
                try:
                    message = json.loads(line.decode("utf-8", errors="replace"))
                except json.JSONDecodeError:
                    self._append_stderr(f"[host] ignored malformed worker line: {line[:200]!r}")
                    continue
                if message.get("method") == "host.call":
                    task = asyncio.create_task(self._handle_host_call(message))
                    self._host_tasks.add(task)
                    task.add_done_callback(self._host_tasks.discard)
                    continue
                request_id = message.get("id")
                if not isinstance(request_id, int):
                    continue
                future = self._pending.pop(request_id, None)
                if future is None or future.done():
                    continue
                if "error" in message:
                    error = message.get("error") or {}
                    future.set_exception(WorkerError(str(error.get("message") or "Plugin tool failed")))
                else:
                    future.set_result(message.get("result"))
        finally:
            self._fail_all_pending(self._failure_message("Plugin worker exited"))

    async def _handle_host_call(self, message: dict[str, Any]) -> None:
        request_id = message.get("id")
        params = message.get("params") or {}
        capability = str(params.get("capability") or "")
        arguments = params.get("arguments") or {}
        try:
            if not isinstance(arguments, dict):
                raise WorkerError("Capability arguments must be an object")
            result = await self.host_handler(capability, arguments)
            await self._write({"id": request_id, "result": result})
        except asyncio.CancelledError:
            try:
                await self._write(
                    {
                        "id": request_id,
                        "error": {
                            "message": "Host capability call was cancelled",
                            "type": "CancelledError",
                        },
                    }
                )
            except WorkerError:
                pass
            raise
        except Exception as exc:  # noqa: BLE001 - denied capabilities return an error to the plugin
            try:
                await self._write(
                    {
                        "id": request_id,
                        "error": {"message": str(exc) or type(exc).__name__, "type": type(exc).__name__},
                    }
                )
            except WorkerError:
                pass

    def _cancel_host_tasks(self) -> None:
        for task in list(self._host_tasks):
            if not task.done():
                task.cancel()

    async def _stderr_loop(self) -> None:
        assert self._process is not None and self._process.stderr is not None
        try:
            while True:
                line = await self._process.stderr.readline()
                if not line:
                    break
                self._append_stderr(line.decode("utf-8", errors="replace"))
        except asyncio.CancelledError:
            raise
        except Exception:  # pragma: no cover - diagnostics must never crash host
            pass

    def _append_stderr(self, text: str) -> None:
        self._stderr_tail = (self._stderr_tail + text)[-4000:]

    def _failure_message(self, prefix: str) -> str:
        tail = self._stderr_tail.strip()
        if tail:
            return f"{prefix}: {tail[-1200:]}"
        return prefix

    def _fail_all_pending(self, message: str) -> None:
        for future in list(self._pending.values()):
            if not future.done():
                future.set_exception(WorkerError(message))

    async def call_tool(self, name: str, arguments: dict[str, Any], *, timeout: float = 120.0) -> Any:
        return await self.request("call_tool", {"name": name, "arguments": arguments}, timeout=timeout)

    async def close(self, *, timeout: float = 3.0) -> None:
        if self._closed:
            return
        self._closed = True
        process = self._process
        if process is not None and process.returncode is None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._write({"id": 0, "method": "shutdown", "params": {}}), timeout=1.0)
            try:
                await asyncio.wait_for(process.wait(), timeout=timeout)
            except (TimeoutError, asyncio.TimeoutError):
                with contextlib.suppress(ProcessLookupError, OSError):
                    process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), timeout=2.0)
                except (TimeoutError, asyncio.TimeoutError):
                    with contextlib.suppress(ProcessLookupError, OSError):
                        process.kill()
                    with contextlib.suppress(Exception):
                        await process.wait()
        for task in (self._reader_task, self._stderr_task):
            if task is not None and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        for task in list(self._host_tasks):
            if not task.done():
                task.cancel()
        self._fail_all_pending("Plugin worker was closed")
