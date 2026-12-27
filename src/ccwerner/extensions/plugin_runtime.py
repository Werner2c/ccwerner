from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from langchain_core.tools import StructuredTool

from ccwerner.core.approvals import PermissionPolicy
from ccwerner.core.execution import http_request, run_shell_command
from ccwerner.core.workspace import WorkspaceError, resolve_workspace_path, workspace_relative
from ccwerner.extensions.errors import CapabilityError
from ccwerner.extensions.manager import ExtensionManager
from ccwerner.extensions.models import ExtensionRecord
from ccwerner.extensions.worker_client import WorkerProcess

MAX_FILE_IO_BYTES = 2_000_000


async def _execute_capability(
    *,
    workspace: Path,
    policy: PermissionPolicy,
    record: ExtensionRecord,
    session_id: str,
    capability: str,
    arguments: dict[str, Any],
    gpu_coordinator: Any | None = None,
    event_sink: Callable[[str, dict[str, Any]], Awaitable[None]] | None = None,
    run_id: str | None = None,
) -> Any:
    await policy.authorize_capability(record, session_id, capability, arguments)
    if capability == "fs.read":
        path = _resolve(workspace, arguments.get("path"))
        if not path.is_file():
            raise CapabilityError(f"File does not exist: {arguments.get('path')}")
        if path.stat().st_size > MAX_FILE_IO_BYTES:
            raise CapabilityError("File is too large for a plugin read (limit 2 MB)")
        return path.read_text(encoding="utf-8", errors="replace")
    if capability == "fs.write":
        path = _resolve(workspace, arguments.get("path"))
        content = arguments.get("content")
        if not isinstance(content, str):
            raise CapabilityError("fs.write requires a string content")
        if len(content.encode("utf-8")) > MAX_FILE_IO_BYTES:
            raise CapabilityError("Content is too large for a plugin write (limit 2 MB)")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return {"ok": True, "path": workspace_relative(workspace, path), "bytes": len(content.encode("utf-8"))}
    if capability == "net.http":
        method = str(arguments.get("method") or "GET").upper()
        url = str(arguments.get("url") or "")
        headers = arguments.get("headers")
        body = arguments.get("body")
        if body is not None and not isinstance(body, str):
            raise CapabilityError("net.http body must be a string")
        timeout_s = arguments.get("timeout_s", 30)
        result = await http_request(
            method, url, headers=headers, body=body, timeout_s=timeout_s, max_bytes=2_000_000
        )
        if result["bytes"] > 400_000:
            result["body"] = result["body"][:400_000]
            result["truncated"] = True
        result.pop("bytes", None)
        return result
    if capability == "shell.exec":
        command = arguments.get("command")
        if not isinstance(command, str) or not command.strip():
            raise CapabilityError("shell.exec requires a non-empty command")
        return await run_shell_command(workspace, command, arguments.get("timeout_s", 60))
    if capability == "gpu.comfyui":
        if gpu_coordinator is None:
            raise CapabilityError("The local GPU coordinator is not available")
        progress = None
        if event_sink is not None and run_id:

            async def report_progress(message: str) -> None:
                await event_sink(
                    "gpu.status",
                    {
                        "run_id": run_id,
                        "session_id": session_id,
                        "message": message,
                    },
                )

            progress = report_progress
        workflows = arguments.get("workflows")
        if isinstance(workflows, list):
            return await gpu_coordinator.run_jobs(
                workflows=workflows,
                config_id=str(arguments.get("config_id") or ""),
                workspace=workspace,
                label=str(arguments.get("label") or arguments.get("config_id") or ""),
                timeout_s=arguments.get("timeout_s", 600),
                progress=progress,
            )
        return await gpu_coordinator.run_job(
            workflow=arguments.get("workflow"),
            config_id=str(arguments.get("config_id") or ""),
            workspace=workspace,
            label=str(arguments.get("label") or arguments.get("config_id") or ""),
            timeout_s=arguments.get("timeout_s", 600),
            progress=progress,
        )
    raise CapabilityError(f"Unsupported capability: {capability}")


def _resolve(workspace: Path, value: Any) -> Path:
    if not isinstance(value, str):
        raise CapabilityError("Capability path must be a string")
    try:
        return resolve_workspace_path(workspace, value)
    except WorkspaceError as exc:
        raise CapabilityError(str(exc)) from exc


class PluginToolSession:
    """Owns plugin workers for one agent run and routes capabilities through policy."""

    def __init__(
        self,
        *,
        manager: ExtensionManager,
        policy: PermissionPolicy,
        session_id: str,
        workspace: Path | None = None,
        python_executable: str | None = None,
        gpu_coordinator: Any | None = None,
        event_sink: Callable[[str, dict[str, Any]], Awaitable[None]] | None = None,
        run_id: str | None = None,
    ):
        self.manager = manager
        self.policy = policy
        self.session_id = session_id
        self.workspace = Path(workspace if workspace is not None else manager.workspace).resolve()
        self.python_executable = python_executable or manager.python_executable
        self.gpu_coordinator = gpu_coordinator
        self.event_sink = event_sink
        self.run_id = run_id
        self._workers: dict[tuple[str, str], WorkerProcess] = {}
        self._worker_locks: dict[tuple[str, str], asyncio.Lock] = {}

    async def _worker_for(self, record: ExtensionRecord) -> WorkerProcess:
        key = (record.extension_id, record.version)
        worker = self._workers.get(key)
        if worker is not None:
            return worker
        self.manager.verify_installed(record)
        package_dir = self.manager.installed_dir(record.extension_id, record.version)

        async def host_handler(capability: str, arguments: dict[str, Any]) -> Any:
            return await _execute_capability(
                workspace=self.workspace,
                policy=self.policy,
                record=record,
                session_id=self.session_id,
                capability=capability,
                arguments=arguments,
                gpu_coordinator=self.gpu_coordinator,
                event_sink=self.event_sink,
                run_id=self.run_id,
            )

        worker = WorkerProcess(
            package_dir, host_handler, python_executable=self.python_executable
        )
        await worker.start()
        self._workers[key] = worker
        return worker

    async def call_tool(
        self,
        record: ExtensionRecord,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        timeout: float | None = None,
    ) -> Any:
        key = (record.extension_id, record.version)
        lock = self._worker_locks.setdefault(key, asyncio.Lock())
        # The worker's stdio protocol handles one call at a time. Serialize the
        # complete call (including worker startup) so parallel tool calls from
        # LangGraph cannot consume each other's responses or start two workers.
        async with lock:
            worker = await self._worker_for(record)
            if timeout is None:
                return await worker.call_tool(tool_name, arguments)
            return await worker.call_tool(tool_name, arguments, timeout=timeout)

    async def close(self) -> None:
        workers = list(self._workers.values())
        self._workers.clear()
        for worker in workers:
            try:
                await worker.close()
            except Exception:  # noqa: BLE001 - best-effort cleanup
                pass


def langchain_tool_result(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, indent=2)


def _plugin_tool_timeout(record: ExtensionRecord, arguments: dict[str, Any]) -> float:
    """Give GPU queue tools time for their declared per-image timeout and batch size."""
    timeout = 120.0
    raw_timeout = arguments.get("timeout_s")
    try:
        requested_timeout = float(raw_timeout) if raw_timeout is not None else 0.0
    except (TypeError, ValueError):
        requested_timeout = 0.0
    if requested_timeout > 0:
        timeout = max(timeout, min(requested_timeout, 3600.0) + 60.0)
    if any(permission.id == "shell.exec" for permission in record.manifest.permissions):
        # ctx.run_command accepts up to 300 seconds; keep the outer worker wait
        # above that so a legitimate command is not reported as a dead worker.
        timeout = max(timeout, 360.0)
    if not any(permission.id == "gpu.comfyui" for permission in record.manifest.permissions):
        return timeout
    try:
        per_item = float(arguments.get("timeout_s") or 600)
    except (TypeError, ValueError):
        per_item = 600.0
    if not 1.0 <= per_item <= 3600.0:
        per_item = min(3600.0, max(1.0, per_item))
    jobs = arguments.get("jobs")
    workflows = arguments.get("workflows")
    if isinstance(jobs, list) and jobs:
        count = len(jobs)
    elif isinstance(workflows, list) and workflows:
        count = len(workflows)
    else:
        count = 1
    # Each queued image can consume its timeout plus ComfyUI/IO overhead. A
    # fixed 120s worker timeout would cancel a legitimate multi-image batch.
    return max(timeout, count * per_item + count * 120.0 + 300.0)


def build_plugin_tools(
    records: list[ExtensionRecord], session: PluginToolSession
) -> list[StructuredTool]:
    tools: list[StructuredTool] = []
    for record in records:
        for decl in record.manifest.tools:
            full_name = f"{record.extension_id}__{decl.name}"

            def make_caller(rec: ExtensionRecord = record, tool_name: str = decl.name):
                async def _call(**kwargs: Any) -> str:
                    try:
                        result = await session.call_tool(
                            rec,
                            tool_name,
                            kwargs,
                            timeout=_plugin_tool_timeout(rec, kwargs),
                        )
                        return langchain_tool_result(result)
                    except Exception as exc:  # noqa: BLE001
                        return json.dumps(
                            {"error": str(exc) or type(exc).__name__}, ensure_ascii=False
                        )

                return _call

            tools.append(
                StructuredTool.from_function(
                    coroutine=make_caller(),
                    name=full_name,
                    description=f"[{record.name}] {decl.description}",
                    args_schema=decl.parameters,
                )
            )
    return tools
