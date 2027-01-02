from __future__ import annotations

import asyncio
import json
import logging
import sys
import uuid
from pathlib import Path
from typing import Any, TextIO

from ccwerner import __version__
from ccwerner.core.approvals import PERMISSION_MODES, ApprovalDecision, ApprovalRequest
from ccwerner.core.attachments import (
    AttachmentError,
    add_attachment,
    remove_attachment,
)
from ccwerner.core.diagnostics import (
    clear_run_artifacts,
    configure_file_logging,
    delete_run_artifacts,
    export_diagnostics,
    read_run_tools,
)
from ccwerner.core.gpu_coordinator import LocalGPUCoordinator
from ccwerner.core.questions import QuestionRequest
from ccwerner.core.runtime import AgentRuntime
from ccwerner.core.settings import REASONING_EFFORTS, SettingsError, SettingsManager
from ccwerner.core.skills import SkillRegistry
from ccwerner.core.storage import Store
from ccwerner.extensions.manager import ExtensionManager

log = logging.getLogger("ccwerner.sidecar")

CORE_TOOL_NAMES = [
    "read_file",
    "write_file",
    "edit_file",
    "deliver_files",
    "list_directory",
    "glob_files",
    "grep_files",
    "run_shell",
    "python_execute",
    "job_output",
    "job_kill",
    "get_attachment_info",
    "read_image",
    "http_request",
    "web_fetch",
    "web_search",
    "update_todos",
    "ask_user",
]
SKILL_TOOL_NAMES = {"load_skill", "read_skill_resource"}


class RPCError(Exception):
    def __init__(self, message: str, *, code: int = -32000, error_type: str | None = None):
        super().__init__(message)
        self.code = code
        self.error_type = error_type


class SidecarServer:
    """Newline-delimited JSON-RPC 2.0 server over a pair of text streams."""

    def __init__(
        self,
        *,
        data_dir: Path,
        workspace: Path,
        stdin: TextIO | None = None,
        stdout: TextIO | None = None,
    ):
        self._in = stdin or sys.stdin
        self._out = stdout or sys.stdout
        self._old_stdout: TextIO | None = None
        self.data_dir = Path(data_dir).resolve()
        self.workspace = Path(workspace).resolve()
        self.workspace.mkdir(parents=True, exist_ok=True)
        configure_file_logging(self.data_dir)
        self.store = Store(self.data_dir)
        recovered = self.store.recover_interrupted_runs()
        if recovered:
            log.warning("Marked %s interrupted run(s) as failed on startup", recovered)
        self.settings = SettingsManager(self.store)
        self.settings.ensure_defaults(self.workspace)
        self.manager = ExtensionManager(self.store, self.data_dir, self.workspace)
        self.gpu_coordinator = LocalGPUCoordinator()
        self.runtime = AgentRuntime(
            store=self.store,
            settings=self.settings,
            manager=self.manager,
            workspace=self.workspace,
            approver=self,
            asker=self,
            gpu_coordinator=self.gpu_coordinator,
        )
        self._write_lock = asyncio.Lock()
        self._pending: dict[str, asyncio.Future[Any]] = {}
        self._pending_seq = 0
        self._request_tasks: set[asyncio.Task[Any]] = set()
        self._run_tasks: dict[str, tuple[asyncio.Task[Any], str]] = {}
        self._stopping = False

    # ---- output -----------------------------------------------------------

    async def _send(self, message: dict[str, Any]) -> None:
        # ASCII-escaped JSON avoids platform console encodings (e.g. GBK on
        # Windows) breaking responses that contain emoji or non-Latin text.
        data = json.dumps(message, ensure_ascii=True, separators=(",", ":")) + "\n"
        async with self._write_lock:
            try:
                self._out.write(data)
                self._out.flush()
            except (BrokenPipeError, OSError, ValueError) as exc:
                log.warning("sidecar output is closed: %s", exc)

    async def send_event(self, event_type: str, payload: dict[str, Any]) -> None:
        await self._send(
            {"jsonrpc": "2.0", "method": "event", "params": {"type": event_type, **payload}}
        )

    async def request_client(self, method: str, params: dict[str, Any]) -> Any:
        self._pending_seq += 1
        request_id = f"srv-{self._pending_seq}"
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        await self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        try:
            return await future
        finally:
            self._pending.pop(request_id, None)

    # ---- server-initiated protocols used by the runtime -------------------

    async def request(self, request: ApprovalRequest) -> ApprovalDecision:
        result = await self.request_client("approval.request", request.to_dict())
        value = result.get("decision") if isinstance(result, dict) else result
        try:
            return ApprovalDecision(str(value))
        except ValueError:
            return ApprovalDecision.deny

    async def ask(self, request: QuestionRequest) -> str:
        result = await self.request_client("user.question", request.to_dict())
        if isinstance(result, dict):
            return str(result.get("answer") or "")
        return str(result or "")

    # ---- request dispatch -------------------------------------------------

    async def _handle_line(self, line: str) -> None:
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            await self._send(
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": "Parse error"},
                }
            )
            return
        if not isinstance(message, dict):
            return
        if "method" in message and message.get("method") is not None:
            task = asyncio.create_task(self._handle_request(message))
            self._request_tasks.add(task)
            task.add_done_callback(self._request_tasks.discard)
            return
        request_id = message.get("id")
        future = self._pending.get(request_id) if isinstance(request_id, str) else None
        if future is not None and not future.done():
            if "error" in message:
                err = message.get("error") or {}
                future.set_exception(
                    RPCError(str(err.get("message") or "Client request failed"), error_type="ClientError")
                )
            else:
                future.set_result(message.get("result"))

    async def _handle_request(self, message: dict[str, Any]) -> None:
        request_id = message.get("id")
        method = str(message.get("method") or "")
        params = message.get("params") or {}
        try:
            if not isinstance(params, dict):
                raise RPCError("params must be an object", code=-32602)
            result = await self._dispatch(method, params)
            await self._send({"jsonrpc": "2.0", "id": request_id, "result": result})
        except RPCError as exc:
            await self._send(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "error": {
                        "code": exc.code,
                        "message": str(exc),
                        "data": {"type": exc.error_type or "RPCError"},
                    },
                }
            )
        except Exception as exc:  # noqa: BLE001 - errors are protocol data
            log.exception("sidecar request failed: %s", method)
            await self._send(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "error": {
                        "code": -32000,
                        "message": str(exc) or type(exc).__name__,
                        "data": {"type": type(exc).__name__},
                    },
                }
            )

    async def _dispatch(self, method: str, params: dict[str, Any]) -> Any:
        handler = getattr(self, f"_rpc_{method.replace('.', '_')}", None)
        if handler is None:
            raise RPCError(f"Unknown method: {method}", code=-32601, error_type="MethodNotFound")
        result = handler(params)
        if asyncio.iscoroutine(result):
            return await result
        return result

    # ---- system & settings ------------------------------------------------

    def _rpc_system_hello(self, params: dict[str, Any]) -> dict[str, Any]:
        settings_view = self.settings.public_view()
        return {
            "version": __version__,
            "workspace": settings_view.get("default_workspace") or str(self.workspace),
            "data_dir": str(self.data_dir),
            "settings": settings_view,
            "extension_count": len(self.manager.list_extensions()),
            "enabled_extension_count": len(self.manager.list_enabled()),
        }

    def _rpc_settings_get(self, params: dict[str, Any]) -> dict[str, Any]:
        return self.settings.public_view()

    async def _rpc_settings_set(self, params: dict[str, Any]) -> dict[str, Any]:
        try:
            result = self.settings.update(
                base_url=params.get("base_url"),
                model=params.get("model"),
                temperature=params.get("temperature"),
                max_output_tokens=params.get("max_output_tokens"),
                max_context_tokens=params.get("max_context_tokens"),
                api_key=params.get("api_key"),
                default_workspace=params.get("default_workspace"),
                show_reasoning=params.get("show_reasoning"),
                langchain=params.get("langchain"),
            )
        except SettingsError as exc:
            raise RPCError(str(exc), error_type="SettingsError") from exc
        await self.send_event("settings.changed", result)
        return result

    # ---- providers --------------------------------------------------------

    def _provider_error(self, exc: Exception) -> RPCError:
        return RPCError(str(exc) or type(exc).__name__, error_type="ProviderError")

    def _rpc_providers_list(self, params: dict[str, Any]) -> list[dict[str, Any]]:
        return self.settings.list_providers()

    async def _providers_changed(self) -> dict[str, Any]:
        view = self.settings.public_view()
        await self.send_event("settings.changed", view)
        return view

    async def _rpc_providers_create(self, params: dict[str, Any]) -> dict[str, Any]:
        try:
            kwargs: dict[str, Any] = {
                "name": str(params.get("name") or ""),
                "base_url": str(params.get("base_url") or ""),
                "model": str(params.get("model") or ""),
                "api_key": params.get("api_key"),
                "temperature": params.get("temperature", 0.2),
                "models": params.get("models"),
                "supports_vision": bool(params.get("supports_vision", True)),
            }
            for key in ("max_output_tokens", "max_context_tokens"):
                if params.get(key) is not None:
                    kwargs[key] = params[key]
            self.settings.create_provider(**kwargs)
        except SettingsError as exc:
            raise self._provider_error(exc) from exc
        return await self._providers_changed()

    async def _rpc_providers_update(self, params: dict[str, Any]) -> dict[str, Any]:
        try:
            self.settings.update_provider(
                str(params.get("provider_id") or ""),
                name=params.get("name"),
                base_url=params.get("base_url"),
                model=params.get("model"),
                api_key=params.get("api_key"),
                temperature=params.get("temperature"),
                max_output_tokens=params.get("max_output_tokens"),
                max_context_tokens=params.get("max_context_tokens"),
                models=params.get("models"),
                supports_vision=params.get("supports_vision"),
            )
        except SettingsError as exc:
            raise self._provider_error(exc) from exc
        return await self._providers_changed()

    async def _rpc_providers_delete(self, params: dict[str, Any]) -> dict[str, Any]:
        try:
            self.settings.delete_provider(str(params.get("provider_id") or ""))
        except SettingsError as exc:
            raise self._provider_error(exc) from exc
        return await self._providers_changed()

    async def _rpc_providers_set_default(self, params: dict[str, Any]) -> dict[str, Any]:
        try:
            self.settings.set_default_provider(str(params.get("provider_id") or ""))
        except SettingsError as exc:
            raise self._provider_error(exc) from exc
        return await self._providers_changed()

    async def _rpc_providers_test(self, params: dict[str, Any]) -> dict[str, Any]:
        try:
            result = await self.settings.test_provider(str(params.get("provider_id") or ""))
        except SettingsError as exc:
            raise self._provider_error(exc) from exc
        await self.send_event("settings.changed", self.settings.public_view())
        return result

    # ---- sessions ---------------------------------------------------------

    def _rpc_sessions_list(self, params: dict[str, Any]) -> list[dict[str, Any]]:
        return self.store.list_sessions()

    def _normalized_workspace(self, value: Any) -> str:
        raw = str(value).strip() if value is not None else ""
        if not raw:
            raw = self.settings.get_default_workspace() or str(self.workspace)
            path = Path(raw).expanduser().resolve()
            try:
                path.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise RPCError(f"Could not create workspace: {exc}", error_type="WorkspaceError") from exc
            if not path.is_dir():
                raise RPCError("Workspace path is not a directory", error_type="WorkspaceError")
            return str(path)
        path = Path(raw).expanduser()
        if not path.is_absolute():
            raise RPCError("Workspace path must be absolute", error_type="WorkspaceError")
        path = path.resolve()
        if not path.is_dir():
            raise RPCError(f"Workspace directory does not exist: {path}", error_type="WorkspaceError")
        return str(path)

    def _validated_provider(self, value: Any) -> str | None:
        if value is None or str(value).strip() == "":
            return None
        provider_id = str(value).strip()
        if not any(provider["id"] == provider_id for provider in self.settings.list_providers()):
            raise RPCError(f"Provider not found: {provider_id}", error_type="ProviderError")
        return provider_id

    def _validated_reasoning(self, value: Any) -> str | None:
        if value is None or str(value).strip() == "":
            return None
        effort = str(value).strip().lower()
        if effort not in REASONING_EFFORTS:
            raise RPCError(f"Unsupported reasoning effort: {effort}", error_type="ValidationError")
        return None if effort == "default" else effort

    def _validated_permission_mode(self, value: Any, *, default: str = "workspace_write") -> str:
        if value is None or str(value).strip() == "":
            return default
        mode = str(value).strip()
        if mode not in PERMISSION_MODES:
            raise RPCError(f"Unsupported permission mode: {mode}", error_type="ValidationError")
        return mode

    def _session_is_running(self, session_id: str) -> bool:
        return any(sid == session_id for _task, sid in self._run_tasks.values())

    def _rpc_sessions_create(self, params: dict[str, Any]) -> dict[str, Any]:
        title = str(params.get("title") or "New chat")[:120]
        workspace = self._normalized_workspace(params.get("workspace"))
        provider_id = self._validated_provider(params.get("provider_id"))
        model = str(params.get("model") or "").strip() or None
        reasoning_effort = self._validated_reasoning(params.get("reasoning_effort"))
        permission_mode = self._validated_permission_mode(params.get("permission_mode"))
        return self.store.create_session(
            title,
            workspace=workspace,
            provider_id=provider_id,
            model=model,
            reasoning_effort=reasoning_effort,
            permission_mode=permission_mode,
        )

    def _rpc_sessions_update(self, params: dict[str, Any]) -> dict[str, Any]:
        session_id = str(params.get("session_id") or "")
        meta = self.store.get_session_meta(session_id)
        if meta is None:
            raise RPCError("Session not found", error_type="NotFound")
        updates: dict[str, Any] = {}
        if "title" in params:
            updates["title"] = params.get("title")
        protected_fields = {
            "workspace",
            "provider_id",
            "model",
            "reasoning_effort",
            "permission_mode",
        }
        if self._session_is_running(session_id) and any(
            field in params for field in protected_fields
        ):
            raise RPCError(
                "Cannot change model, permission mode or workspace while the session is running",
                error_type="Busy",
            )
        if "workspace" in params:
            updates["workspace"] = self._normalized_workspace(params.get("workspace"))
        if "provider_id" in params:
            updates["provider_id"] = self._validated_provider(params.get("provider_id"))
        if "model" in params:
            updates["model"] = str(params.get("model") or "").strip() or None
        if "reasoning_effort" in params:
            updates["reasoning_effort"] = self._validated_reasoning(
                params.get("reasoning_effort")
            )
        if "permission_mode" in params:
            updates["permission_mode"] = self._validated_permission_mode(
                params.get("permission_mode")
            )
        try:
            updated = self.store.update_session(session_id, **updates)
        except ValueError as exc:
            raise RPCError(str(exc), error_type="ValidationError") from exc
        if updated is None:
            raise RPCError("Session not found", error_type="NotFound")
        return updated

    def _rpc_sessions_get(self, params: dict[str, Any]) -> dict[str, Any]:
        session = self.store.get_session(str(params.get("session_id") or ""))
        if session is None:
            raise RPCError("Session not found", error_type="NotFound")
        return session

    def _rpc_sessions_delete(self, params: dict[str, Any]) -> dict[str, Any]:
        session_id = str(params.get("session_id") or "")
        if self._session_is_running(session_id):
            raise RPCError("Cannot delete a session while it is running", error_type="Busy")
        deleted = self.store.delete_session(session_id)
        self.runtime.forget_session(session_id)
        return {"deleted": deleted}

    # ---- chat & runs ------------------------------------------------------

    async def _rpc_chat_send(self, params: dict[str, Any]) -> dict[str, Any]:
        session_id = str(params.get("session_id") or "")
        text = str(params.get("text") or "").strip()
        raw_attachments = params.get("attachment_ids") or []
        if not isinstance(raw_attachments, list) or not all(
            isinstance(item, str) for item in raw_attachments
        ):
            raise RPCError("attachment_ids must be a list of strings", code=-32602)
        attachment_ids = list(dict.fromkeys(raw_attachments))
        if not session_id or (not text and not attachment_ids):
            raise RPCError(
                "session_id and either text or attachments are required", code=-32602
            )
        if self.store.get_session_meta(session_id) is None:
            raise RPCError("Session not found", error_type="NotFound")
        if self._session_is_running(session_id):
            raise RPCError("This session already has an active run", error_type="Busy")
        run_id = uuid.uuid4().hex
        task = asyncio.create_task(
            self._run_chat(run_id, session_id, text, attachment_ids=attachment_ids)
        )
        self._run_tasks[run_id] = (task, session_id)
        task.add_done_callback(lambda _t, rid=run_id: self._run_tasks.pop(rid, None))
        return {"run_id": run_id, "session_id": session_id, "accepted": True}

    async def _rpc_chat_cancel(self, params: dict[str, Any]) -> dict[str, Any]:
        session_id = str(params.get("session_id") or "")
        if not session_id:
            raise RPCError("session_id is required", code=-32602)
        if self.store.get_session_meta(session_id) is None:
            raise RPCError("Session not found", error_type="NotFound")
        tasks = [
            task
            for task, sid in self._run_tasks.values()
            if sid == session_id and not task.done()
        ]
        for task in tasks:
            task.cancel()
        return {"session_id": session_id, "cancelled": bool(tasks)}

    async def _run_chat(
        self,
        run_id: str,
        session_id: str,
        text: str,
        *,
        attachment_ids: list[str] | None = None,
    ) -> None:
        try:
            await self.runtime.run(
                session_id=session_id,
                run_id=run_id,
                user_text=text,
                emit=self.send_event,
                attachment_ids=attachment_ids,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.exception("chat run failed before the runtime could report it")
            await self.send_event(
                "run.failed",
                {
                    "run_id": run_id,
                    "session_id": session_id,
                    "status": "failed",
                    "error": str(exc) or type(exc).__name__,
                },
            )

    def _rpc_runs_list(self, params: dict[str, Any]) -> list[dict[str, Any]]:
        session_id = params.get("session_id")
        limit = int(params.get("limit") or 100)
        return self.store.list_runs(str(session_id) if session_id else None, max(1, min(limit, 500)))

    def _rpc_runs_get(self, params: dict[str, Any]) -> dict[str, Any]:
        run = self.store.get_run(str(params.get("run_id") or ""))
        if run is None:
            raise RPCError("Run not found", error_type="NotFound")
        run["tools"] = read_run_tools(self.data_dir, run["id"])
        return run

    def _rpc_runs_delete(self, params: dict[str, Any]) -> dict[str, Any]:
        run_id = str(params.get("run_id") or "")
        if not run_id:
            raise RPCError("run_id is required", code=-32602)
        if run_id in self._run_tasks:
            raise RPCError("Cannot delete a run while it is active", error_type="Busy")
        deleted = self.store.delete_run(run_id)
        if deleted:
            delete_run_artifacts(self.data_dir, run_id)
        return {"deleted": deleted}

    def _rpc_runs_clear(self, params: dict[str, Any]) -> dict[str, Any]:
        if self._run_tasks:
            raise RPCError("Cannot clear logs while a run is active", error_type="Busy")
        result = self.store.clear_logs()
        clear_run_artifacts(self.data_dir)
        return result

    def _rpc_diagnostics_export(self, params: dict[str, Any]) -> dict[str, Any]:
        return export_diagnostics(self.data_dir)

    # ---- attachments ------------------------------------------------------

    def _rpc_attachments_add(self, params: dict[str, Any]) -> dict[str, Any]:
        session_id = str(params.get("session_id") or "")
        if not session_id:
            raise RPCError("session_id is required", code=-32602)
        try:
            return add_attachment(
                self.store,
                self.data_dir,
                session_id=session_id,
                path=params.get("path"),
                name=params.get("name"),
                data_base64=params.get("data_base64"),
                mime_type=params.get("mime_type"),
            )
        except AttachmentError as exc:
            raise RPCError(str(exc), error_type="AttachmentError") from exc

    def _rpc_attachments_remove(self, params: dict[str, Any]) -> dict[str, Any]:
        session_id = str(params.get("session_id") or "")
        attachment_id = str(params.get("attachment_id") or "")
        if not session_id or not attachment_id:
            raise RPCError("session_id and attachment_id are required", code=-32602)
        try:
            removed = remove_attachment(self.store, session_id, attachment_id)
        except AttachmentError as exc:
            raise RPCError(str(exc), error_type="AttachmentError") from exc
        return {"removed": removed}

    # ---- extensions -------------------------------------------------------

    def _rpc_extensions_list(self, params: dict[str, Any]) -> list[dict[str, Any]]:
        return [record.to_dict(details=False) for record in self.manager.list_extensions()]

    def _rpc_extensions_list_skills(self, params: dict[str, Any]) -> list[dict[str, Any]]:
        return self.manager.list_skills()

    def _rpc_extensions_get(self, params: dict[str, Any]) -> dict[str, Any]:
        version = params.get("version")
        record = self.manager.get_extension(
            str(params.get("extension_id") or ""), str(version) if version else None
        )
        return record.to_dict(details=True)

    def _rpc_extensions_inspect(self, params: dict[str, Any]) -> dict[str, Any]:
        path = params.get("path")
        if not isinstance(path, str) or not path:
            raise RPCError("path is required", code=-32602)
        return self.manager.inspect(path)

    def _rpc_extensions_inspect_skill(self, params: dict[str, Any]) -> dict[str, Any]:
        path = params.get("path")
        if not isinstance(path, str) or not path:
            raise RPCError("path is required", code=-32602)
        return self.manager.inspect_skill(path)

    async def _rpc_extensions_install_skill(self, params: dict[str, Any]) -> dict[str, Any]:
        path = params.get("path")
        if not isinstance(path, str) or not path:
            raise RPCError("path is required", code=-32602)
        records = await self.manager.install_skill(path)
        for record in records:
            await self._extension_changed(record)
        return {"installed": [record.to_dict(details=True) for record in records]}

    def _rpc_extensions_skill_files(self, params: dict[str, Any]) -> list[dict[str, Any]]:
        version = params.get("version")
        return self.manager.list_skill_files(
            str(params.get("extension_id") or ""), str(version) if version else None
        )

    def _rpc_extensions_read_skill_file(self, params: dict[str, Any]) -> dict[str, Any]:
        version = params.get("version")
        return self.manager.read_skill_file(
            str(params.get("extension_id") or ""),
            str(version) if version else None,
            str(params.get("path") or ""),
        )

    def _rpc_extensions_write_skill_file(self, params: dict[str, Any]) -> dict[str, Any]:
        version = params.get("version")
        record = self.manager.write_skill_file(
            str(params.get("extension_id") or ""),
            str(version) if version else None,
            str(params.get("path") or ""),
            str(params.get("content") or ""),
        )
        asyncio.create_task(self._extension_changed(record))
        return record.to_dict(details=True)

    async def _rpc_extensions_install(self, params: dict[str, Any]) -> dict[str, Any]:
        path = params.get("path")
        if not isinstance(path, str) or not path:
            raise RPCError("path is required", code=-32602)
        granted = params.get("granted_permissions") or []
        if not isinstance(granted, list):
            raise RPCError("granted_permissions must be a list", code=-32602)
        inspection = self.manager.inspect(path)
        if (inspection.get("manifest") or {}).get("type") != "plugin":
            raise RPCError(
                "extensions.install accepts plugins only; import skill packages with the skill importer",
                code=-32602,
            )
        record = await self.manager.install(
            path,
            granted_permissions=granted,
            auto_enable=bool(params.get("auto_enable", True)),
            allow_unverified=bool(params.get("allow_unverified", False)),
        )
        await self._extension_changed(record)
        return record.to_dict(details=True)

    async def _extension_changed(self, record) -> None:
        await self.send_event("extension.changed", {"extension": record.to_dict(details=True)})

    def _rpc_extensions_enable(self, params: dict[str, Any]) -> dict[str, Any]:
        record = self.manager.enable(
            str(params.get("extension_id") or ""),
            params.get("version"),
            allow_unverified=bool(params.get("allow_unverified", False)),
        )
        asyncio.create_task(self._extension_changed(record))
        return record.to_dict(details=True)

    def _rpc_extensions_disable(self, params: dict[str, Any]) -> dict[str, Any]:
        record = self.manager.disable(str(params.get("extension_id") or ""), params.get("version"))
        asyncio.create_task(self._extension_changed(record))
        return record.to_dict(details=True)

    def _rpc_extensions_rollback(self, params: dict[str, Any]) -> dict[str, Any]:
        record = self.manager.rollback(str(params.get("extension_id") or ""))
        asyncio.create_task(self._extension_changed(record))
        return record.to_dict(details=True)

    def _rpc_extensions_uninstall(self, params: dict[str, Any]) -> dict[str, Any]:
        record = self.manager.uninstall(str(params.get("extension_id") or ""), params.get("version"))
        asyncio.create_task(self._extension_changed(record))
        return record.to_dict(details=True)

    async def _rpc_extensions_test(self, params: dict[str, Any]) -> dict[str, Any]:
        record = await self.manager.rerun_tests(
            str(params.get("extension_id") or ""), params.get("version")
        )
        await self._extension_changed(record)
        return record.to_dict(details=True)

    def _rpc_extensions_grants(self, params: dict[str, Any]) -> list[dict[str, Any]]:
        return self.manager.list_grants()

    def _rpc_extensions_revoke_grant(self, params: dict[str, Any]) -> dict[str, Any]:
        revoked = self.manager.revoke_grant(
            str(params.get("extension_id") or ""),
            str(params.get("version") or ""),
            str(params.get("permission") or ""),
            str(params.get("scope") or ""),
        )
        return {"revoked": revoked}

    def _rpc_tools_list(self, params: dict[str, Any]) -> dict[str, Any]:
        core_names = list(CORE_TOOL_NAMES)
        if SkillRegistry(self.manager).has_skills():
            core_names.extend(sorted(SKILL_TOOL_NAMES))
        core = [{"name": name, "source": "core"} for name in core_names]
        plugin = []
        for record in self.manager.list_enabled():
            for tool in record.manifest.tools:
                plugin.append(
                    {
                        "name": f"{record.extension_id}__{tool.name}",
                        "source": record.extension_id,
                        "description": tool.description,
                    }
                )
        return {"core": core, "plugin": plugin}

    # ---- lifecycle --------------------------------------------------------

    async def serve(self) -> None:
        # Keep stdout exclusively for protocol messages.
        self._old_stdout = sys.stdout
        sys.stdout = sys.stderr
        log.info("CCWerner sidecar %s ready (workspace=%s)", __version__, self.workspace)
        try:
            while True:
                line = await asyncio.to_thread(self._in.readline)
                if not line:
                    break
                await self._handle_line(line)
        finally:
            await self.shutdown()
            if self._old_stdout is not None:
                sys.stdout = self._old_stdout

    async def shutdown(self) -> None:
        if self._stopping:
            return
        self._stopping = True
        tasks = [task for task, _sid in self._run_tasks.values() if not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for future in list(self._pending.values()):
            if not future.done():
                future.set_exception(RPCError("Sidecar is shutting down"))
        pending = [t for t in self._request_tasks if not t.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        await self.runtime.shutdown()
