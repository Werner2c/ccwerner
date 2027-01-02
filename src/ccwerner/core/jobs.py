"""Bounded foreground commands and persistent background jobs.

This module owns process creation and output draining. A foreground timeout can
be promoted without cancelling ``communicate()`` or losing already-produced
bytes; only cancellation or an explicit job_kill terminates the process tree.
"""

from __future__ import annotations

import asyncio
import codecs
import os
import shutil
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ccwerner.core.process_tree import ProcessTree

MAX_CAPTURE_CHARS = 2_000_000
MAX_OUTPUT_PAGE = 50_000
_CREATE_NO_WINDOW = getattr(asyncio.subprocess, "CREATE_NO_WINDOW", 0)


def _iso_now() -> str:
    from ccwerner.core.storage import utcnow

    return utcnow()


def shell_argv(command: str) -> list[str]:
    """Return the explicit command interpreter invoked for run_shell."""
    if os.name == "nt":
        executable = (
            shutil.which("pwsh")
            or shutil.which("powershell")
            or shutil.which("powershell.exe")
        )
        if executable:
            return [
                executable,
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                command,
            ]
        return [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/s", "/c", command]
    return ["/bin/sh", "-lc", command]


def _failure_code(exit_code: int, stdout: str, stderr: str) -> tuple[str, str, str, bool]:
    text = f"{stderr}\n{stdout}".casefold()
    if exit_code in (9009, 127, 126) or any(
        token in text
        for token in (
            "is not recognized as the name of a cmdlet",
            "is not recognized as an internal or external command",
            "command not found",
            "not recognized as a name of a cmdlet",
            "不是内部或外部命令",
        )
    ):
        return (
            "COMMAND_NOT_FOUND",
            f"命令或可执行文件不存在（退出码 {exit_code}）。",
            "Windows 下 run_shell 使用 PowerShell。运行 Python 代码请改用 python_execute；不要反复尝试 python/py 别名，也不要重试整盘搜索。",
            True,
        )
    if any(
        token in text
        for token in (
            "access is denied",
            "permission denied",
            "拒绝访问",
            "权限不足",
            "unauthorizedaccess",
            "not authorized",
        )
    ):
        return (
            "ACCESS_DENIED",
            f"系统拒绝访问目标（退出码 {exit_code}）。",
            "检查路径与权限；不要通过更宽泛的整盘搜索或提权来绕过审批。",
            False,
        )
    if any(
        token in text
        for token in (
            "cannot find path",
            "could not find a part",
            "no such file or directory",
            "cannot find the file",
            "file not found",
            "系统找不到指定的路径",
        )
    ):
        return (
            "FILE_NOT_FOUND",
            f"命令引用的文件或目录不存在（退出码 {exit_code}）。",
            "使用 glob_files 或 list_directory 在当前工作区或给定附件路径内确认名称，再重试。",
            True,
        )
    detail = (stderr.strip() or stdout.strip()).splitlines()
    suffix = f"：{detail[-1][:240]}" if detail else ""
    return (
        "NONZERO_EXIT",
        f"命令以非零退出码 {exit_code} 结束{suffix}",
        "阅读 stderr/stdout 与日志，修正命令或输入后再决定是否重试；不要原样重复同一失败命令。",
        False,
    )


def _command_envelope(
    *,
    ok: bool,
    status: str,
    exit_code: int | None,
    timed_out: bool = False,
    error_code: str | None = None,
    message: str = "",
    hint: str = "",
    retryable: bool = False,
    duration_ms: int = 0,
    stdout: str = "",
    stderr: str = "",
) -> dict[str, Any]:
    return {
        "ok": ok,
        "status": status,
        "exit_code": exit_code,
        "timed_out": timed_out,
        "error_code": error_code,
        "message": message,
        "hint": hint,
        "retryable": retryable,
        "duration_ms": duration_ms,
        "stdout": stdout,
        "stderr": stderr,
    }


@dataclass
class Job:
    id: str
    kind: str
    command_preview: str
    workspace: Path
    timeout_ms: int
    process: asyncio.subprocess.Process
    tree: ProcessTree
    created_at: str = field(default_factory=_iso_now)
    started_monotonic: float = field(default_factory=time.monotonic)
    finished_monotonic: float | None = None
    status: str = "running"
    exit_code: int | None = None
    stdout_bytes: int = 0
    stderr_bytes: int = 0
    capture_truncated: bool = False
    cancel_requested: bool = False
    done: asyncio.Event = field(default_factory=asyncio.Event)
    _capture: list[str] = field(default_factory=list)
    _capture_len: int = 0
    _stdout_parts: list[str] = field(default_factory=list)
    _stderr_parts: list[str] = field(default_factory=list)
    _stdout_chars: int = 0
    _stderr_chars: int = 0
    _decoders: dict[str, codecs.IncrementalDecoder] = field(default_factory=dict)
    _tasks: list[asyncio.Task[Any]] = field(default_factory=list)

    def _append(self, channel: str, raw: bytes) -> None:
        if channel == "stdout":
            self.stdout_bytes += len(raw)
            target = self._stdout_parts
            attr = "_stdout_chars"
        else:
            self.stderr_bytes += len(raw)
            target = self._stderr_parts
            attr = "_stderr_chars"
        decoder = self._decoders.setdefault(
            channel, codecs.getincrementaldecoder("utf-8")(errors="replace")
        )
        text = decoder.decode(raw)
        used = getattr(self, attr)
        if used < MAX_CAPTURE_CHARS:
            kept = text[: MAX_CAPTURE_CHARS - used]
            target.append(kept)
            setattr(self, attr, used + len(kept))
            if len(kept) < len(text):
                self.capture_truncated = True
        remaining = MAX_CAPTURE_CHARS - self._capture_len
        if remaining > 0:
            kept_combined = text[:remaining]
            self._capture.append(kept_combined)
            self._capture_len += len(kept_combined)
            if len(kept_combined) < len(text):
                self.capture_truncated = True
        elif text:
            self.capture_truncated = True

    def _finish_capture(self) -> None:
        for channel, decoder in self._decoders.items():
            tail = decoder.decode(b"", final=True)
            if not tail:
                continue
            target = self._stdout_parts if channel == "stdout" else self._stderr_parts
            attr = "_stdout_chars" if channel == "stdout" else "_stderr_chars"
            used = getattr(self, attr)
            if used < MAX_CAPTURE_CHARS:
                target.append(tail[: MAX_CAPTURE_CHARS - used])
                setattr(self, attr, used + min(len(tail), MAX_CAPTURE_CHARS - used))
            remaining = MAX_CAPTURE_CHARS - self._capture_len
            if remaining > 0:
                self._capture.append(tail[:remaining])
                self._capture_len += min(len(tail), remaining)

    @property
    def stdout(self) -> str:
        return "".join(self._stdout_parts)

    @property
    def stderr(self) -> str:
        return "".join(self._stderr_parts)

    @property
    def captured(self) -> str:
        return "".join(self._capture)

    @property
    def duration_ms(self) -> int:
        end = self.finished_monotonic if self.finished_monotonic is not None else time.monotonic()
        return max(0, round((end - self.started_monotonic) * 1000))

    def result(self) -> dict[str, Any]:
        job_id = {"job_id": self.id}
        if self.status == "running":
            return {
                **_command_envelope(
                    ok=True,
                    status="running",
                    exit_code=None,
                    message=f"后台任务已启动（job_id={self.id}）。",
                    hint=(
                        f"不要重复提交同一命令。使用 job_output(job_id={self.id!r}) 读取进度；"
                        f"需要终止时使用 job_kill(job_id={self.id!r})。"
                    ),
                    duration_ms=self.duration_ms,
                ),
                "output_truncated": self.capture_truncated,
                **job_id,
            }
        if self.cancel_requested:
            return {
                **_command_envelope(
                    ok=False,
                    status="cancelled",
                    exit_code=self.exit_code,
                    error_code="CANCELLED",
                    message="任务已取消，进程树已终止。",
                    hint="不要假设命令没有产生部分副作用；检查工作区后再决定下一步。",
                    retryable=True,
                    duration_ms=self.duration_ms,
                    stdout=self.stdout,
                    stderr=self.stderr,
                ),
                "output_truncated": self.capture_truncated,
                **job_id,
            }
        code = self.exit_code if self.exit_code is not None else -1
        if code == 0:
            return {
                **_command_envelope(
                    ok=True,
                    status="done",
                    exit_code=0,
                    message="命令执行成功。",
                    duration_ms=self.duration_ms,
                    stdout=self.stdout,
                    stderr=self.stderr,
                ),
                "output_truncated": self.capture_truncated,
                **job_id,
            }
        error_code, message, hint, retryable = _failure_code(code, self.stdout, self.stderr)
        return {
            **_command_envelope(
                ok=False,
                status="done",
                exit_code=code,
                error_code=error_code,
                message=message,
                hint=hint,
                retryable=retryable,
                duration_ms=self.duration_ms,
                stdout=self.stdout,
                stderr=self.stderr,
            ),
            "output_truncated": self.capture_truncated,
            **job_id,
        }


class JobManager:
    """Own processes for one sidecar/runtime and expose job_output/job_kill."""

    def __init__(self, *, max_retained_jobs: int = 128):
        self._jobs: dict[str, Job] = {}
        self._order: list[str] = []
        self._max_retained_jobs = max_retained_jobs

    def get(self, job_id: str) -> Job | None:
        return self._jobs.get(job_id)

    def _remember(self, job: Job) -> None:
        self._jobs[job.id] = job
        self._order.append(job.id)
        while len(self._order) > self._max_retained_jobs:
            oldest = self._order[0]
            candidate = self._jobs.get(oldest)
            if candidate is not None and candidate.status == "running":
                break
            self._order.pop(0)
            self._jobs.pop(oldest, None)

    def _spawn_kwargs(self) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
        }
        if os.name == "nt":
            kwargs["creationflags"] = _CREATE_NO_WINDOW
        else:
            kwargs["start_new_session"] = True
        return kwargs

    def _register(
        self,
        process: asyncio.subprocess.Process,
        *,
        kind: str,
        preview: str,
        workspace: Path,
        timeout_ms: int,
    ) -> Job:
        tree = ProcessTree(process)
        job = Job(
            id=f"job-{uuid.uuid4().hex[:12]}",
            kind=kind,
            command_preview=preview[:240],
            workspace=Path(workspace),
            timeout_ms=timeout_ms,
            process=process,
            tree=tree,
        )
        self._remember(job)
        for channel, stream in (("stdout", process.stdout), ("stderr", process.stderr)):
            job._tasks.append(asyncio.create_task(self._drain(job, channel, stream)))
        job._tasks.append(asyncio.create_task(self._monitor(job)))
        return job

    async def _drain(self, job: Job, channel: str, stream: Any) -> None:
        if stream is None:
            return
        try:
            while True:
                raw = await stream.read(4096)
                if not raw:
                    break
                job._append(channel, raw)
        except (asyncio.CancelledError, OSError, ValueError):
            pass

    async def _monitor(self, job: Job) -> None:
        try:
            await job.process.wait()
            readers = [task for task in job._tasks if task is not asyncio.current_task()]
            if readers:
                await asyncio.gather(*readers, return_exceptions=True)
            job._finish_capture()
            job.exit_code = job.process.returncode
            job.status = "cancelled" if job.cancel_requested else "done"
        finally:
            if job.finished_monotonic is None:
                job.finished_monotonic = time.monotonic()
            job.done.set()
            job.tree.close()

    async def start(
        self,
        argv: list[str],
        *,
        workspace: Path,
        kind: str,
        preview: str,
        timeout_ms: int,
        env: dict[str, str] | None = None,
    ) -> Job:
        kwargs = self._spawn_kwargs()
        if env is not None:
            kwargs["env"] = env
        process = await asyncio.create_subprocess_exec(
            *argv,
            cwd=str(workspace),
            **kwargs,
        )
        return self._register(
            process,
            kind=kind,
            preview=preview,
            workspace=workspace,
            timeout_ms=timeout_ms,
        )

    async def start_shell(
        self,
        workspace: Path,
        command: str,
        *,
        timeout_ms: int = 60_000,
    ) -> Job:
        return await self.start(
            shell_argv(command),
            workspace=Path(workspace),
            kind="shell",
            preview=command,
            timeout_ms=max(1, int(timeout_ms)),
        )

    async def start_python(
        self,
        workspace: Path,
        code: str,
        *,
        timeout_ms: int = 30_000,
    ) -> Job:
        env = os.environ.copy()
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        interpreter_args = (
            ["--python-exec", code] if getattr(sys, "frozen", False) else ["-c", code]
        )
        return await self.start(
            [sys.executable, *interpreter_args],
            workspace=Path(workspace),
            kind="python",
            preview=code,
            timeout_ms=max(1, int(timeout_ms)),
            env=env,
        )

    async def wait_foreground(
        self, job: Job, *, timeout_ms: int | None = None, promote: bool = True
    ) -> dict[str, Any]:
        effective_ms = max(1, int(timeout_ms if timeout_ms is not None else job.timeout_ms))
        try:
            await asyncio.wait_for(asyncio.shield(job.done.wait()), timeout=effective_ms / 1000)
        except TimeoutError:
            if promote:
                return {
                    **job.result(),
                    "ok": False,
                    "timed_out": True,
                    "error_code": "TIMEOUT",
                    "message": (
                        f"命令在 {effective_ms / 1000:g} 秒内未结束，已继续在后台运行（job_id={job.id}）。"
                    ),
                    "hint": (
                        f"不要原样重试或重复提交。使用 job_output(job_id={job.id!r}) 读取结果，"
                        f"或 job_kill(job_id={job.id!r}) 结束进程树。"
                    ),
                    "retryable": False,
                    "duration_ms": job.duration_ms,
                }
            await self.terminate(job)
            return {
                **job.result(),
                "ok": False,
                "status": "cancelled",
                "timed_out": True,
                "error_code": "TIMEOUT",
                "message": (
                    f"命令在 {effective_ms / 1000:g} 秒后超时，已终止整棵进程树。"
                ),
                "hint": (
                    "检查命令是否等待交互输入或启动过慢；可改用 python_execute、缩短任务，"
                    "或设置 run_in_background=true 后用 job_output 读取。不要盲目重复同一命令。"
                ),
                "retryable": True,
                "duration_ms": job.duration_ms,
            }
        except asyncio.CancelledError:
            await self.terminate(job)
            raise
        return job.result()

    async def terminate(self, job: Job) -> dict[str, Any]:
        if job.status == "running" and job.process.returncode is None:
            job.cancel_requested = True
            await job.tree.terminate()
            try:
                await asyncio.wait_for(asyncio.shield(job.done.wait()), timeout=5)
            except TimeoutError:
                pass
        return job.result()

    async def kill(self, job_id: str) -> dict[str, Any] | None:
        job = self.get(job_id)
        if job is None:
            return None
        return await self.terminate(job)

    def output(self, job_id: str, *, offset: int = 0, max_chars: int = 12_000) -> dict[str, Any] | None:
        job = self.get(job_id)
        if job is None:
            return None
        text = job.captured
        start = max(0, min(int(offset), len(text)))
        limit = max(1, min(int(max_chars), MAX_OUTPUT_PAGE))
        page = text[start : start + limit]
        next_offset = start + len(page)
        result = job.result()
        return {
            "ok": True,
            "job_id": job.id,
            "status": job.status,
            "done": job.status != "running",
            "exit_code": job.exit_code,
            "timed_out": False,
            "error_code": None,
            "message": (
                "任务仍在运行；可稍后再次调用 job_output。"
                if job.status == "running"
                else "任务已结束。"
            ),
            "output": page,
            "offset": start,
            "next_offset": next_offset,
            "has_more": next_offset < len(text),
            "captured_chars": len(text),
            "stdout_bytes": job.stdout_bytes,
            "stderr_bytes": job.stderr_bytes,
            "capture_truncated": job.capture_truncated,
            "command_error_code": result.get("error_code"),
            "command_message": result.get("message"),
            "command_hint": result.get("hint"),
        }

    async def shutdown(self) -> None:
        running = [job for job in self._jobs.values() if job.status == "running"]
        if running:
            await asyncio.gather(*(self.terminate(job) for job in running), return_exceptions=True)


def spawn_error_envelope(exc: BaseException, *, timeout_ms: int) -> dict[str, Any]:
    if isinstance(exc, PermissionError):
        code, hint = "ACCESS_DENIED", "检查工作目录、可执行文件和权限；不要尝试绕过审批。"
    elif isinstance(exc, (FileNotFoundError, NotADirectoryError)):
        code, hint = "FILE_NOT_FOUND", "确认 workdir 和可执行文件存在；文件发现请用 glob_files。"
    else:
        code, hint = "SPAWN_FAILED", "命令没有启动。检查解释器和参数后再决定是否重试。"
    return _command_envelope(
        ok=False,
        status="failed",
        exit_code=None,
        error_code=code,
        message=f"无法启动命令：{exc}",
        hint=hint,
        retryable=code != "ACCESS_DENIED",
        duration_ms=0,
    ) | {"timeout_ms": timeout_ms}
