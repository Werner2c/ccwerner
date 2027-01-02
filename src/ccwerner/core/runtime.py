from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware, SummarizationMiddleware
from langchain.agents.middleware.summarization import DEFAULT_SUMMARY_PROMPT
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.messages.utils import get_buffer_string
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.errors import GraphRecursionError

from ccwerner.core.approvals import (
    Approver,
    PermissionMode,
    PermissionPolicy,
    normalize_permission_mode,
    reset_current_run_id,
    set_current_run_id,
)
from ccwerner.core.attachments import (
    attachment_meta,
    build_model_user_content,
    get_attachment_rows,
    materialize_messages,
    materialize_workspace_attachment,
)
from ccwerner.core.deliverables import (
    changed_deliverable_paths,
    deliverable_metadata,
    snapshot_workspace,
)
from ccwerner.core.diagnostics import RunObserver, tool_result_summary
from ccwerner.core.jobs import JobManager
from ccwerner.core.questions import Asker, UnavailableAsker
from ccwerner.core.settings import SettingsManager, compute_token_budget
from ccwerner.core.skills import SkillRegistry
from ccwerner.core.storage import Store
from ccwerner.core.tool_results import MAX_TOOL_RESULT_CHARS, bound_tool_result
from ccwerner.core.tools import ToolContext, build_core_tools, build_system_prompt
from ccwerner.core.workspace import resolve_any_path
from ccwerner.extensions.manager import ExtensionManager
from ccwerner.extensions.plugin_runtime import PluginToolSession, build_plugin_tools

EmitFn = Callable[[str, dict[str, Any]], Awaitable[None]]
AGENT_RECURSION_LIMIT = 100
log = logging.getLogger(__name__)

INTERRUPTED_TOOL_RESULT = (
    "Execution was interrupted before a result was available. "
    "Do not assume the operation did not take effect; check before retrying."
)


class _GPULeaseMiddleware(AgentMiddleware):
    """Hold the global GPU lease around every LLM model call in the agent."""

    def __init__(self, gpu_coordinator: Any):
        super().__init__()
        self.gpu_coordinator = gpu_coordinator

    async def awrap_model_call(self, request: Any, handler: Any) -> Any:
        async with self.gpu_coordinator.llm_lease():
            return await handler(request)


class _AttachmentMaterializerMiddleware(AgentMiddleware):
    """Put normalized images in the outgoing provider request, never checkpoint state."""

    def __init__(
        self,
        *,
        data_dir: Path,
        session_id: str,
        store: Store,
        supports_vision: bool,
    ):
        super().__init__()
        self.data_dir = data_dir
        self.session_id = session_id
        self.store = store
        self.supports_vision = supports_vision

    async def awrap_model_call(self, request: Any, handler: Any) -> Any:
        messages = materialize_messages(
            list(request.messages),
            data_dir=self.data_dir,
            session_id=self.session_id,
            store=self.store,
            supports_vision=self.supports_vision,
        )
        return await handler(request.override(messages=messages))


class _ToolExecutionMiddleware(AgentMiddleware):
    """Measure, bound and trace every tool result before it reaches the model."""

    def __init__(self, *, observer: RunObserver, data_dir: Path, run_id: str):
        super().__init__()
        self.observer = observer
        self.data_dir = data_dir
        self.run_id = run_id
        self.records: dict[str, dict[str, Any]] = {}

    async def awrap_tool_call(self, request: Any, handler: Any) -> Any:
        call = dict(getattr(request, "tool_call", {}) or {})
        call_id = str(call.get("id") or "tool-call")
        name = str(call.get("name") or getattr(getattr(request, "tool", None), "name", "tool"))
        args = call.get("args") or {}
        self.observer.tool_started(call_id, name, args)
        try:
            result = await handler(request)
        except asyncio.CancelledError as exc:
            record = self.observer.tool_finished(
                call_id=call_id,
                name=name,
                raw_text="",
                args=args,
                exception=exc,
                cancelled=True,
            )
            self.records[call_id] = record
            raise
        except Exception as exc:  # noqa: BLE001 - re-raised after diagnostics
            record = self.observer.tool_finished(
                call_id=call_id,
                name=name,
                raw_text=str(exc),
                args=args,
                exception=exc,
            )
            self.records[call_id] = record
            raise
        if isinstance(result, ToolMessage):
            raw = (
                result.content
                if isinstance(result.content, str)
                else json.dumps(result.content, ensure_ascii=False, default=str)
            )
            bounded, spill = bound_tool_result(
                raw, data_dir=self.data_dir, run_id=self.run_id, call_id=call_id
            )
            record = self.observer.tool_finished(
                call_id=call_id,
                name=name,
                raw_text=raw,
                args=args,
                spill_path=spill,
                processed_chars=len(bounded),
            )
            self.records[call_id] = record
            if bounded != raw:
                return result.model_copy(update={"content": bounded})
            return result
        return result


def _gated_summarizer(model: Any, gpu_coordinator: Any) -> Any:
    async def summarize(messages: list[Any]) -> str:
        async with gpu_coordinator.llm_lease():
            prompt = DEFAULT_SUMMARY_PROMPT.format(
                messages=get_buffer_string(messages, format="xml")
            ).rstrip()
            response = await model.ainvoke([HumanMessage(content=prompt)])
            return _content_text(getattr(response, "content", "")) or str(
                getattr(response, "content", "")
            )

    return summarize


async def _await_finalization(awaitable: Awaitable[Any]) -> Any:
    """Finish cleanup even when the surrounding run is cancelled a second time."""
    task = asyncio.ensure_future(awaitable)
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            # The run was already marked cancelled (or completed just before a
            # late cancel). Keep waiting for the bounded finalization task so
            # the run row, checkpoint and active-session marker cannot leak.
            continue
    return task.result()


async def _repair_interrupted_tool_calls(agent: Any, config: dict[str, Any]) -> None:
    """Close unresolved tool calls so the next turn starts from valid graph state."""
    try:
        snapshot = await agent.aget_state(config)
        messages = list(snapshot.values.get("messages", []))
    except Exception:  # noqa: BLE001 - cancellation repair is best effort
        return
    answered = {
        getattr(message, "tool_call_id", None)
        for message in messages
        if getattr(message, "type", "") == "tool"
    }
    pending: list[dict[str, Any]] = []
    seen: set[str] = set()
    for message in messages:
        if not isinstance(message, AIMessage):
            continue
        for call in message.tool_calls or []:
            call_id = str(call.get("id") or "")
            if call_id and call_id not in answered and call_id not in seen:
                pending.append(call)
                seen.add(call_id)
    if not pending:
        return
    updates = [
        ToolMessage(
            content=INTERRUPTED_TOOL_RESULT,
            tool_call_id=str(call.get("id")),
            name=str(call.get("name") or ""),
        )
        for call in pending
    ]
    try:
        await agent.aupdate_state(config, {"messages": updates}, as_node="tools")
    except Exception:  # noqa: BLE001 - leave the original cancellation intact
        return


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                item_type = item.get("type")
                if item_type in ("text", "text_delta") and isinstance(item.get("text"), str):
                    parts.append(item["text"])
                elif "text" in item and isinstance(item["text"], str) and item_type is None:
                    parts.append(item["text"])
        return "".join(parts)
    return ""


def _reasoning_text(value: Any) -> str:
    if value is None:
        return ""
    parts: list[str] = []
    additional = getattr(value, "additional_kwargs", None)
    if isinstance(additional, dict):
        for key in ("reasoning_content", "reasoning"):
            candidate = additional.get(key)
            if isinstance(candidate, dict):
                candidate = candidate.get("content") or candidate.get("summary")
            if isinstance(candidate, str) and candidate:
                parts.append(candidate)
    if not parts:
        blocks = getattr(value, "content_blocks", None)
        if blocks is None:
            blocks = getattr(value, "content", None)
        if isinstance(blocks, list):
            for item in blocks:
                if not isinstance(item, dict):
                    continue
                item_type = item.get("type")
                if item_type in ("reasoning", "thinking", "reasoning_content"):
                    text = item.get("text") or item.get("reasoning") or item.get("thinking")
                    if isinstance(text, str) and text:
                        parts.append(text)
    unique: list[str] = []
    for part in parts:
        if part not in unique:
            unique.append(part)
    return "".join(unique)


def _jsonable(value: Any, limit: int = 4000) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        result: Any = value
    elif isinstance(value, dict):
        result = value
    elif isinstance(value, list):
        result = value
    else:
        result = str(value)
    try:
        text = json.dumps(result, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = json.dumps(str(result), ensure_ascii=False)
    if len(text) > limit:
        return {"truncated": True, "text": text[:limit]}
    return result


class AgentRuntime:
    def __init__(
        self,
        *,
        store: Store,
        settings: SettingsManager,
        manager: ExtensionManager,
        workspace: Path,
        approver: Approver | None = None,
        asker: Asker | None = None,
        checkpointer: Any | None = None,
        model: Any | None = None,
        gpu_coordinator: Any | None = None,
    ):
        self.store = store
        self.settings = settings
        self.manager = manager
        self.workspace = Path(workspace).resolve()
        self.data_dir = manager.data_dir
        self.policy = PermissionPolicy(store=store, workspace=self.workspace, approver=approver)
        self.asker: Asker = asker or UnavailableAsker()
        self._checkpointer = checkpointer
        self._model = model
        self.gpu_coordinator = gpu_coordinator
        self.jobs = JobManager()
        self._active_sessions: set[str] = set()
        self._session_policies: dict[str, PermissionPolicy] = {}

    async def shutdown(self) -> None:
        await self.jobs.shutdown()

    def set_approver(self, approver: Approver) -> None:
        self.policy.approver = approver
        for policy in self._session_policies.values():
            policy.approver = approver

    def set_asker(self, asker: Asker) -> None:
        self.asker = asker

    def forget_session(self, session_id: str) -> None:
        self._session_policies.pop(session_id, None)

    @asynccontextmanager
    async def _checkpointer_context(self) -> AsyncIterator[Any]:
        if self._checkpointer is not None:
            yield self._checkpointer
            return
        db_path = self.data_dir / "checkpoints.sqlite"
        async with AsyncSqliteSaver.from_conn_string(str(db_path)) as saver:
            await saver.setup()
            yield saver

    def _session_workspace(self, meta: dict[str, Any]) -> Path:
        raw = meta.get("workspace") or self.settings.get_default_workspace()
        if raw:
            workspace = Path(str(raw)).expanduser().resolve()
            if not workspace.exists():
                if meta.get("workspace"):
                    raise RuntimeError(f"Workspace directory no longer exists: {workspace}")
                workspace.mkdir(parents=True, exist_ok=True)
            if not workspace.is_dir():
                raise RuntimeError(f"Workspace path is not a directory: {workspace}")
            return workspace
        self.workspace.mkdir(parents=True, exist_ok=True)
        return self.workspace

    async def _record_deliverables(
        self,
        *,
        session_id: str,
        run_id: str,
        items: list[dict[str, Any]],
        emit: EmitFn,
    ) -> list[dict[str, Any]]:
        if items:
            self.store.add_deliverables(session_id, run_id, items)
        current = self.store.list_deliverables(session_id, run_id)
        await emit(
            "deliverables.updated",
            {
                "run_id": run_id,
                "session_id": session_id,
                "deliverables": current,
            },
        )
        return current

    async def _deliver_explicit_paths(
        self,
        *,
        workspace: Path,
        session_id: str,
        run_id: str,
        paths: list[str],
        emit: EmitFn,
    ) -> dict[str, Any]:
        metadata: list[dict[str, Any]] = []
        delivered: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        for raw in paths:
            try:
                target = resolve_any_path(workspace, raw)
                item = deliverable_metadata(target)
            except Exception as exc:  # noqa: BLE001 - report each bad path to the model
                errors.append({"path": raw, "error": str(exc) or type(exc).__name__})
                continue
            metadata.append(item)
            delivered.append(
                {
                    "name": item["name"],
                    "path": item["path"],
                    "kind": item["kind"],
                    "size": item["size"],
                }
            )
        if metadata:
            await self._record_deliverables(
                session_id=session_id,
                run_id=run_id,
                items=metadata,
                emit=emit,
            )
        return {"delivered": delivered, "errors": errors}

    def _policy_for(self, session_id: str, workspace: Path, mode: str) -> PermissionPolicy:
        cached = self._session_policies.get(session_id)
        if (
            cached is not None
            and cached.workspace == workspace
            and cached.permission_mode == mode
        ):
            cached.approver = self.policy.approver
            return cached
        policy = PermissionPolicy(
            store=self.store,
            workspace=workspace,
            approver=self.policy.approver,
            permission_mode=mode,
        )
        self._session_policies[session_id] = policy
        return policy

    async def run(
        self,
        *,
        session_id: str,
        run_id: str,
        user_text: str,
        emit: EmitFn,
        attachment_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        if session_id in self._active_sessions:
            raise RuntimeError("This session already has an active run")
        self._active_sessions.add(session_id)
        token = set_current_run_id(run_id)
        status = "completed"
        cancelled = False
        error: str | None = None
        tool_calls = 0
        assistant_text = ""
        reasoning_text = ""
        plugin_session: PluginToolSession | None = None
        workspace: Path | None = None
        workspace_before: dict[str, Any] | None = None
        observer = RunObserver(self.data_dir, run_id, session_id)
        tool_middleware: _ToolExecutionMiddleware | None = None
        try:
            meta = self.store.get_session_meta(session_id)
            if meta is None:
                raise RuntimeError("Session not found")
            self.store.create_run(run_id, session_id)
            workspace = self._session_workspace(meta)
            try:
                workspace_before = snapshot_workspace(workspace)
            except Exception:  # noqa: BLE001 - snapshot is best effort
                log.warning("Could not snapshot workspace for deliverables", exc_info=True)
            mode = normalize_permission_mode(meta.get("permission_mode"))
            policy = self._policy_for(session_id, workspace, mode)
            attachment_rows = get_attachment_rows(self.store, session_id, attachment_ids or [])
            attachment_metas = [attachment_meta(row) for row in attachment_rows]
            for row in attachment_rows:
                materialize_workspace_attachment(workspace, self.data_dir, row)
            stored_text = user_text.strip()
            if not stored_text and attachment_rows:
                stored_text = "已发送附件：" + ", ".join(
                    str(row["name"]) for row in attachment_rows
                )
            self.store.add_message(
                session_id,
                "user",
                stored_text,
                attachments=attachment_metas,
                run_id=run_id,
            )
            observer.run_started(
                permission_mode=mode,
                attachment_ids=[str(row["id"]) for row in attachment_rows],
            )
            await emit("run.started", {"run_id": run_id, "session_id": session_id})
            max_output_tokens, max_context_tokens = self.settings.resolve_model_limits(
                provider_id=meta.get("provider_id")
            )
            token_budget = compute_token_budget(max_output_tokens, max_context_tokens)
            supports_vision = True
            if self._model is not None:
                model = self._model
            else:
                config = self.settings.resolve_model_config(
                    provider_id=meta.get("provider_id"),
                    model=meta.get("model"),
                    reasoning_effort=meta.get("reasoning_effort"),
                )
                supports_vision = config.supports_vision
                model = self.settings.build_chat_model(
                    streaming=True,
                    provider_id=meta.get("provider_id"),
                    model=meta.get("model"),
                    reasoning_effort=meta.get("reasoning_effort"),
                )
            user_content = build_model_user_content(
                self.data_dir,
                attachment_rows,
                user_text,
                supports_vision=supports_vision,
                workspace=workspace,
            )
            skills = SkillRegistry(self.manager)
            records = self.manager.list_enabled()
            plugin_session = PluginToolSession(
                manager=self.manager,
                policy=policy,
                session_id=session_id,
                workspace=workspace,
                python_executable=self.manager.python_executable,
                gpu_coordinator=self.gpu_coordinator,
                event_sink=emit,
                run_id=run_id,
            )
            ctx = ToolContext(
                workspace=workspace,
                policy=policy,
                session_id=session_id,
                skills=skills,
                asker=self.asker,
                event_sink=emit,
                deliver_files=lambda paths: self._deliver_explicit_paths(
                    workspace=workspace,
                    session_id=session_id,
                    run_id=run_id,
                    paths=paths,
                    emit=emit,
                ),
                permission_mode=mode,
                allow_outside_workspace=mode == PermissionMode.full_access.value,
                store=self.store,
                data_dir=self.data_dir,
                jobs=self.jobs,
                supports_vision=supports_vision,
            )
            tools = build_core_tools(ctx)
            plugin_records = [r for r in records if r.manifest.tools]
            tools.extend(build_plugin_tools(plugin_records, plugin_session))
            system_prompt = build_system_prompt(
                workspace,
                skills.summaries(),
                permission_mode=mode,
                max_output_tokens=max_output_tokens,
                max_context_tokens=max_context_tokens,
                input_token_budget=token_budget.input_token_budget,
                compression_trigger_tokens=token_budget.compression_trigger_tokens,
            )
            config = {
                "configurable": {"thread_id": session_id},
                "recursion_limit": AGENT_RECURSION_LIMIT,
            }
            tool_middleware = _ToolExecutionMiddleware(
                observer=observer, data_dir=self.data_dir, run_id=run_id
            )
            middleware: list[Any] = [tool_middleware]
            if self.gpu_coordinator is not None:
                middleware.append(_GPULeaseMiddleware(self.gpu_coordinator))
            summary_kwargs: dict[str, Any] = {}
            if self.gpu_coordinator is not None:
                summary_kwargs["summarizer"] = _gated_summarizer(
                    model, self.gpu_coordinator
                )
            middleware.append(
                SummarizationMiddleware(
                    model,
                    trigger=("tokens", token_budget.compression_trigger_tokens),
                    keep=("tokens", token_budget.compression_keep_tokens),
                    trim_tokens_to_summarize=token_budget.summary_input_tokens,
                    **summary_kwargs,
                )
            )
            middleware.append(
                _AttachmentMaterializerMiddleware(
                    data_dir=self.data_dir,
                    session_id=session_id,
                    store=self.store,
                    supports_vision=supports_vision,
                )
            )
            pending_tool_calls: list[dict[str, Any]] = []
            started_ids: dict[str, str] = {}
            started_times: dict[str, float] = {}

            def claim_tool_call(name: str, fallback: str) -> str:
                for index, call in enumerate(pending_tool_calls):
                    if str(call.get("name") or "") == name:
                        return str(pending_tool_calls.pop(index).get("id") or fallback)
                return fallback

            def event_finished_payload(
                event: dict[str, Any],
                *,
                text: str,
                fallback_id: str,
                forced_error: bool = False,
                error_code: str | None = None,
            ) -> dict[str, Any]:
                call_id = fallback_id
                output = event.get("data", {}).get("output")
                output_id = getattr(output, "tool_call_id", None)
                if isinstance(output_id, str) and output_id:
                    call_id = output_id
                if not forced_error and len(text) > MAX_TOOL_RESULT_CHARS:
                    text, _spill = bound_tool_result(
                        text,
                        data_dir=self.data_dir,
                        run_id=run_id,
                        call_id=call_id,
                    )
                record = tool_middleware.records.get(call_id, {}) if tool_middleware else {}
                summary = tool_result_summary(text)
                duration_ms = record.get("duration_ms")
                if duration_ms is None:
                    started_at = started_times.get(str(event.get("run_id") or ""))
                    if started_at is not None:
                        import time

                        duration_ms = max(0, round((time.monotonic() - started_at) * 1000))
                return {
                    "run_id": run_id,
                    "session_id": session_id,
                    "tool_call_id": call_id,
                    "name": event.get("name"),
                    "output": text[:8000],
                    "is_error": bool(forced_error or summary["is_error"]),
                    "duration_ms": duration_ms,
                    "error_code": error_code or summary.get("error_code"),
                    "job_id": summary.get("job_id"),
                    "status": "error"
                    if (forced_error or summary["is_error"])
                    else "done",
                }

            async with self._checkpointer_context() as checkpointer:
                agent = create_agent(
                    model,
                    tools=tools,
                    system_prompt=system_prompt,
                    middleware=middleware,
                    checkpointer=checkpointer,
                    name="ccwerner_agent",
                )
                try:
                    # A previous process may have died after an AI tool_call was
                    # checkpointed but before its ToolMessage was written.
                    await _repair_interrupted_tool_calls(agent, config)
                    async for event in agent.astream_events(
                        {"messages": [{"role": "user", "content": user_content}]},
                        config=config,
                        version="v2",
                    ):
                        event_type = event.get("event")
                        if event_type == "on_chat_model_end":
                            output = event.get("data", {}).get("output")
                            for call in getattr(output, "tool_calls", None) or []:
                                if isinstance(call, dict) and call.get("id"):
                                    pending_tool_calls.append(call)
                        elif event_type == "on_chat_model_stream":
                            chunk = event.get("data", {}).get("chunk")
                            reasoning_delta = _reasoning_text(chunk)
                            if reasoning_delta:
                                reasoning_text += reasoning_delta
                                await emit(
                                    "reasoning.delta",
                                    {
                                        "run_id": run_id,
                                        "session_id": session_id,
                                        "delta": reasoning_delta,
                                    },
                                )
                            delta = _content_text(getattr(chunk, "content", ""))
                            if delta:
                                assistant_text += delta
                                await emit(
                                    "message.delta",
                                    {
                                        "run_id": run_id,
                                        "session_id": session_id,
                                        "delta": delta,
                                    },
                                )
                        elif event_type == "on_tool_start":
                            tool_calls += 1
                            name = str(event.get("name") or "tool")
                            langchain_run_id = str(event.get("run_id") or "")
                            call_id = claim_tool_call(name, f"{langchain_run_id}:{name}")
                            started_ids[langchain_run_id] = call_id
                            started_times[langchain_run_id] = asyncio.get_running_loop().time()
                            await emit(
                                "tool.started",
                                {
                                    "run_id": run_id,
                                    "session_id": session_id,
                                    "tool_call_id": call_id,
                                    "name": event.get("name"),
                                    "input": _jsonable(event.get("data", {}).get("input")),
                                },
                            )
                        elif event_type == "on_tool_end":
                            output = event.get("data", {}).get("output")
                            content: Any = getattr(output, "content", output)
                            text = content if isinstance(content, str) else json.dumps(
                                content, ensure_ascii=False, default=str
                            )
                            langchain_run_id = str(event.get("run_id") or "")
                            fallback_id = started_ids.get(
                                langchain_run_id, str(event.get("run_id") or "")
                            )
                            await emit(
                                "tool.finished",
                                event_finished_payload(
                                    event, text=text, fallback_id=fallback_id
                                ),
                            )
                        elif event_type == "on_tool_error":
                            error_value = event.get("data", {}).get("error")
                            langchain_run_id = str(event.get("run_id") or "")
                            fallback_id = started_ids.get(
                                langchain_run_id, str(event.get("run_id") or "")
                            )
                            await emit(
                                "tool.finished",
                                event_finished_payload(
                                    event,
                                    text=str(error_value),
                                    fallback_id=fallback_id,
                                    forced_error=True,
                                    error_code="TOOL_EXCEPTION",
                                ),
                            )
                    if not assistant_text or not reasoning_text:
                        state = await agent.aget_state(config)
                        messages = (state.values or {}).get("messages", []) if state else []
                        for message in reversed(messages):
                            if getattr(message, "type", "") != "ai":
                                continue
                            if not reasoning_text:
                                fallback_reasoning = _reasoning_text(message)
                                if fallback_reasoning:
                                    reasoning_text = fallback_reasoning
                                    await emit(
                                        "reasoning.delta",
                                        {
                                            "run_id": run_id,
                                            "session_id": session_id,
                                            "delta": fallback_reasoning,
                                        },
                                    )
                            if not assistant_text:
                                fallback = _content_text(getattr(message, "content", ""))
                                if fallback:
                                    assistant_text = fallback
                                    await emit(
                                        "message.delta",
                                        {
                                            "run_id": run_id,
                                            "session_id": session_id,
                                            "delta": fallback,
                                        },
                                    )
                            break
                except asyncio.CancelledError:
                    await _repair_interrupted_tool_calls(agent, config)
                    raise
                except GraphRecursionError:
                    # A step-limit exception can also leave a tool_call open.
                    await _repair_interrupted_tool_calls(agent, config)
                    raise
        except asyncio.CancelledError:
            cancelled = True
            status = "cancelled"
            error = "Generation stopped by user"
        except GraphRecursionError:
            status = "failed"
            error = (
                f"运行达到最大步骤限制（{AGENT_RECURSION_LIMIT}），任务未完成，已自动停止。"
                "可以缩小任务范围，或继续发送消息让模型接着处理。"
            )
        except Exception as exc:  # noqa: BLE001 - run failures become run events
            status = "failed"
            error = str(exc) or type(exc).__name__
        finally:
            try:
                if plugin_session is not None:
                    try:
                        await _await_finalization(plugin_session.close())
                    except Exception:  # noqa: BLE001 - cleanup must not leak run state
                        log.warning("Could not close the plugin session", exc_info=True)
            finally:
                self._active_sessions.discard(session_id)
                reset_current_run_id(token)

        async def _finalize() -> dict[str, Any]:
            if workspace is not None and workspace_before is not None:
                try:
                    workspace_after = snapshot_workspace(workspace)
                    auto_items: list[dict[str, Any]] = []
                    for relative in changed_deliverable_paths(workspace_before, workspace_after):
                        try:
                            auto_items.append(
                                deliverable_metadata(
                                    workspace.joinpath(*relative.split("/"))
                                )
                            )
                        except (OSError, ValueError):
                            continue
                    if auto_items:
                        await self._record_deliverables(
                            session_id=session_id,
                            run_id=run_id,
                            items=auto_items,
                            emit=emit,
                        )
                except Exception:  # noqa: BLE001 - deliverables must not fail a finished run
                    log.warning("Could not collect workspace deliverables", exc_info=True)

            if status == "completed" or (
                status == "cancelled" and (assistant_text or reasoning_text)
            ):
                self.store.add_message(
                    session_id,
                    "assistant",
                    assistant_text,
                    reasoning_content=reasoning_text,
                    run_id=run_id,
                )
            self.store.finish_run(run_id, status, error=error, tool_calls=tool_calls)
            try:
                observer.run_finished(status=status, tool_calls=tool_calls, error=error)
            except OSError:
                log.warning("Could not write run diagnostics", exc_info=True)
            if status == "completed":
                await emit(
                    "run.finished",
                    {
                        "run_id": run_id,
                        "session_id": session_id,
                        "status": "completed",
                        "tool_calls": tool_calls,
                    },
                )
            elif status == "cancelled":
                await emit(
                    "run.cancelled",
                    {
                        "run_id": run_id,
                        "session_id": session_id,
                        "status": "cancelled",
                        "tool_calls": tool_calls,
                    },
                )
            else:
                await emit(
                    "run.failed",
                    {
                        "run_id": run_id,
                        "session_id": session_id,
                        "status": "failed",
                        "error": error,
                        "tool_calls": tool_calls,
                    },
                )
            return {
                "run_id": run_id,
                "status": status,
                "error": error,
                "tool_calls": tool_calls,
            }

        result = await _await_finalization(_finalize())
        if cancelled:
            raise asyncio.CancelledError()
        return result
