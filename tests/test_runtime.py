from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool

import ccwerner.core.runtime as runtime_module
from ccwerner.core.approvals import ApprovalDecision, AutoApprover
from ccwerner.core.runtime import AgentRuntime, _repair_interrupted_tool_calls
from ccwerner.core.settings import SettingsManager
from ccwerner.core.storage import Store
from ccwerner.core.tools import build_system_prompt
from ccwerner.extensions.manager import ExtensionManager


class ScriptedChatModel(BaseChatModel):
    responses: list[AIMessage]
    index: int = 0
    seen_messages: list[list[Any]] = []

    @property
    def _llm_type(self) -> str:
        return "scripted-test-model"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "ScriptedChatModel":
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.seen_messages.append(list(messages))
        if self.index >= len(self.responses):
            raise RuntimeError("The scripted test model ran out of responses")
        message = self.responses[self.index]
        self.index += 1
        return ChatResult(generations=[ChatGeneration(message=message)])

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        return self._generate(messages, stop=stop, run_manager=run_manager, **kwargs)


class BlockingChatModel(BaseChatModel):
    gate: Any = None
    calls: int = 0
    seen_messages: list[list[Any]] = []

    @property
    def _llm_type(self) -> str:
        return "blocking-test-model"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "BlockingChatModel":
        return self

    def _generate(self, messages: list[BaseMessage], **kwargs: Any) -> ChatResult:
        raise NotImplementedError

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.seen_messages.append(list(messages))
        self.calls += 1
        if self.calls == 1 and self.gate is not None:
            await self.gate.wait()
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content="Follow-up answer."))])


class SummaryAwareChatModel(BaseChatModel):
    answers: list[str]
    index: int = 0
    summary_prompt_calls: int = 0
    seen_messages: list[list[Any]] = []

    @property
    def _llm_type(self) -> str:
        return "summary-aware-test-model"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "SummaryAwareChatModel":
        return self

    def _generate(self, messages: list[BaseMessage], **kwargs: Any) -> ChatResult:
        return self._answer(messages)

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        return self._answer(messages)

    def _answer(self, messages: list[BaseMessage]) -> ChatResult:
        self.seen_messages.append(list(messages))
        text = " ".join(str(getattr(message, "content", "")) for message in messages)
        if "Context Extraction Assistant" in text:
            self.summary_prompt_calls += 1
            return ChatResult(
                generations=[
                    ChatGeneration(message=AIMessage(content="Summary of earlier context."))
                ]
            )
        if self.index >= len(self.answers):
            raise RuntimeError("The summary-aware test model ran out of answers")
        answer = self.answers[self.index]
        self.index += 1
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=answer))])


def _runtime(
    store: Store,
    manager: ExtensionManager,
    workspace: Path,
    model: ScriptedChatModel,
    approver=None,
    gpu=None,
) -> AgentRuntime:
    return AgentRuntime(
        store=store,
        settings=SettingsManager(store),
        manager=manager,
        workspace=workspace,
        approver=approver or AutoApprover(ApprovalDecision.allow_once),
        model=model,
        gpu_coordinator=gpu,
    )


class CountingGPUCoordinator:
    def __init__(self) -> None:
        self.acquires = 0
        self.active = 0
        self.max_active = 0

    @asynccontextmanager
    async def llm_lease(self):
        self.acquires += 1
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            yield
        finally:
            self.active -= 1


async def test_runtime_streams_tool_run_and_persists_messages(
    store: Store, manager: ExtensionManager, workspace: Path
) -> None:
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "write_file",
                        "args": {"path": "hello.txt", "content": "hello world"},
                        "id": "call_write",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="Done: wrote hello.txt."),
        ],
        disable_streaming=True,
    )
    runtime = _runtime(store, manager, workspace, model)
    session = store.create_session()
    events: list[tuple[str, dict[str, Any]]] = []

    async def emit(event_type: str, payload: dict[str, Any]) -> None:
        events.append((event_type, payload))

    result = await runtime.run(
        session_id=session["id"], run_id="run-1", user_text="Write hello.txt", emit=emit
    )
    assert result["status"] == "completed"
    assert (workspace / "hello.txt").read_text(encoding="utf-8") == "hello world"
    types = [e[0] for e in events]
    assert "run.started" in types and "run.finished" in types
    assert "tool.started" in types and "tool.finished" in types
    finished = next(payload for kind, payload in events if kind == "tool.finished")
    assert finished["name"] == "write_file"
    assert "hello.txt" in finished["output"]
    deltas = "".join(payload["delta"] for kind, payload in events if kind == "message.delta")
    assert deltas == "Done: wrote hello.txt."
    messages = store.list_messages(session["id"])
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[1]["content"] == "Done: wrote hello.txt."
    run = store.get_run("run-1")
    assert run and run["status"] == "completed" and run["tool_calls"] == 1


async def test_runtime_keeps_history_between_runs(
    store: Store, manager: ExtensionManager, workspace: Path
) -> None:
    model = ScriptedChatModel(
        responses=[AIMessage(content="First answer."), AIMessage(content="Second answer.")],
        disable_streaming=True,
    )
    runtime = _runtime(store, manager, workspace, model)
    session = store.create_session()

    async def emit(event_type: str, payload: dict[str, Any]) -> None:
        return None

    await runtime.run(session_id=session["id"], run_id="r1", user_text="First question", emit=emit)
    await runtime.run(session_id=session["id"], run_id="r2", user_text="Second question", emit=emit)
    assert len(model.seen_messages) == 2
    second_call_text = " ".join(
        str(getattr(m, "content", "")) for m in model.seen_messages[1]
    )
    assert "First question" in second_call_text
    assert "First answer." in second_call_text
    assert "Second question" in second_call_text


async def test_runtime_plugin_tool_end_to_end(
    store: Store,
    manager: ExtensionManager,
    workspace: Path,
    example_extensions: Path,
    make_extension_zip,
) -> None:
    extension_zip = make_extension_zip(example_extensions / "workspace-notes")
    inspection = manager.inspect(extension_zip)
    granted = [{"id": p["id"], "scope": p["scope"]} for p in inspection["permissions"]]
    record = await manager.install(extension_zip, granted_permissions=granted)
    assert record.enabled

    approver = AutoApprover(ApprovalDecision.allow_once)
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "workspace-notes__create_note",
                        "args": {"path": "notes/first.md", "content": "# First\n"},
                        "id": "call_note",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="Created notes/first.md."),
        ],
        disable_streaming=True,
    )
    runtime = _runtime(store, manager, workspace, model, approver)
    session = store.create_session()
    events: list[tuple[str, dict[str, Any]]] = []

    async def emit(event_type: str, payload: dict[str, Any]) -> None:
        events.append((event_type, payload))

    result = await runtime.run(
        session_id=session["id"], run_id="run-plugin", user_text="Make a note", emit=emit
    )
    assert result["status"] == "completed"
    assert (workspace / "notes" / "first.md").read_text(encoding="utf-8") == "# First\n"
    assert len(approver.requests) == 1
    assert approver.requests[0].permission == "fs.write"
    tool_finished = [p for k, p in events if k == "tool.finished"]
    assert tool_finished and '"ok": true' in tool_finished[0]["output"]
    run = store.get_run("run-plugin")
    assert run and run["tool_calls"] == 1
    assert any(a["decision"] == "allowed:once" and a["extension_id"] == "workspace-notes" for a in run["audit"])


async def test_runtime_plugin_denial_is_reported_to_model(
    store: Store,
    manager: ExtensionManager,
    workspace: Path,
    example_extensions: Path,
    make_extension_zip,
) -> None:
    extension_zip = make_extension_zip(example_extensions / "workspace-notes")
    inspection = manager.inspect(extension_zip)
    await manager.install(
        extension_zip,
        granted_permissions=[{"id": p["id"], "scope": p["scope"]} for p in inspection["permissions"]],
    )
    approver = AutoApprover(ApprovalDecision.deny)
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "workspace-notes__create_note",
                        "args": {"path": "notes/denied.md", "content": "# No\n"},
                        "id": "call_denied",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="The permission was denied, so the note was not created."),
        ],
        disable_streaming=True,
    )
    runtime = _runtime(store, manager, workspace, model, approver)
    session = store.create_session()
    events: list[tuple[str, dict[str, Any]]] = []

    async def emit(event_type: str, payload: dict[str, Any]) -> None:
        events.append((event_type, payload))

    result = await runtime.run(
        session_id=session["id"], run_id="run-denied", user_text="Make a note", emit=emit
    )
    assert result["status"] == "completed"
    assert not (workspace / "notes" / "denied.md").exists()
    finished = [p for k, p in events if k == "tool.finished"]
    assert finished and finished[0]["is_error"] is True
    assert "Permission denied: fs.write" in finished[0]["output"]


async def test_runtime_streams_and_persists_reasoning(
    store: Store, manager: ExtensionManager, workspace: Path
) -> None:
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="The answer is 2.",
                additional_kwargs={"reasoning_content": "The user asks one plus one."},
            )
        ],
        disable_streaming=True,
    )
    runtime = _runtime(store, manager, workspace, model)
    session = store.create_session()
    events: list[tuple[str, dict[str, Any]]] = []

    async def emit(event_type: str, payload: dict[str, Any]) -> None:
        events.append((event_type, payload))

    result = await runtime.run(
        session_id=session["id"], run_id="run-reasoning", user_text="1+1?", emit=emit
    )
    assert result["status"] == "completed"
    reasoning = "".join(payload["delta"] for kind, payload in events if kind == "reasoning.delta")
    assert "one plus one" in reasoning
    messages = store.list_messages(session["id"])
    assistant = next(message for message in messages if message["role"] == "assistant")
    assert "The answer is 2." in assistant["content"]
    assert "one plus one" in assistant["reasoning_content"]


async def test_runtime_uses_session_workspace_and_full_access_for_plugin(
    store: Store,
    manager: ExtensionManager,
    workspace: Path,
    tmp_path: Path,
    example_extensions: Path,
    make_extension_zip,
) -> None:
    extension_zip = make_extension_zip(example_extensions / "workspace-notes")
    inspection = manager.inspect(extension_zip)
    await manager.install(
        extension_zip,
        granted_permissions=[{"id": p["id"], "scope": p["scope"]} for p in inspection["permissions"]],
    )
    session_workspace = tmp_path / "another-workspace"
    session_workspace.mkdir()
    approver = AutoApprover(ApprovalDecision.allow_once)
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "workspace-notes__create_note",
                        "args": {"path": "notes/full.md", "content": "# Full\n"},
                        "id": "call_full",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="Created."),
        ],
        disable_streaming=True,
    )
    runtime = _runtime(store, manager, workspace, model, approver)
    session = store.create_session(
        workspace=str(session_workspace), permission_mode="full_access"
    )

    async def emit(event_type: str, payload: dict[str, Any]) -> None:
        return None

    result = await runtime.run(
        session_id=session["id"], run_id="run-full", user_text="Write it", emit=emit
    )
    assert result["status"] == "completed"
    assert (session_workspace / "notes" / "full.md").read_text(encoding="utf-8") == "# Full\n"
    assert not (workspace / "notes" / "full.md").exists()
    assert approver.requests == []
    audit = store.list_audit()
    assert any(row["decision"] == "allowed:full_access" for row in audit)


async def test_runtime_cancel_marks_run_cancelled_and_allows_follow_up(
    store: Store, manager: ExtensionManager, workspace: Path
) -> None:
    gate = asyncio.Event()
    model = BlockingChatModel(gate=gate, disable_streaming=True)
    runtime = _runtime(store, manager, workspace, model)
    session = store.create_session()
    events: list[tuple[str, dict[str, Any]]] = []

    async def emit(event_type: str, payload: dict[str, Any]) -> None:
        events.append((event_type, payload))

    task = asyncio.create_task(
        runtime.run(session_id=session["id"], run_id="run-cancel", user_text="First", emit=emit)
    )
    for _ in range(100):
        if any(kind == "run.started" for kind, _payload in events):
            break
        await asyncio.sleep(0.01)
    assert any(kind == "run.started" for kind, _payload in events)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    else:
        raise AssertionError("cancelling the run should propagate CancelledError")

    assert any(kind == "run.cancelled" for kind, _payload in events)
    assert not any(kind == "run.finished" for kind, _payload in events)
    run = store.get_run("run-cancel")
    assert run is not None and run["status"] == "cancelled"
    assert run["finished_at"] is not None

    gate.set()
    result = await asyncio.wait_for(
        runtime.run(
            session_id=session["id"],
            run_id="run-after-cancel",
            user_text="Second",
            emit=emit,
        ),
        timeout=5,
    )
    assert result["status"] == "completed"


async def test_repair_interrupted_tool_calls_closes_pending_calls() -> None:
    class FakeAgent:
        def __init__(self) -> None:
            self.updated: tuple[dict[str, Any], dict[str, Any], str] | None = None

        async def aget_state(self, _config: dict[str, Any]) -> Any:
            messages = [
                HumanMessage(content="start"),
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "write_file",
                            "args": {"path": "a.txt", "content": "x"},
                            "id": "call_pending",
                            "type": "tool_call",
                        }
                    ],
                ),
                ToolMessage(content="already done", tool_call_id="call_done", name="read_file"),
            ]
            return SimpleNamespace(values={"messages": messages})

        async def aupdate_state(
            self, config: dict[str, Any], values: dict[str, Any], *, as_node: str
        ) -> None:
            self.updated = (config, values, as_node)

    agent = FakeAgent()
    config = {"configurable": {"thread_id": "thread-1"}}
    await _repair_interrupted_tool_calls(agent, config)
    assert agent.updated is not None
    _config, values, node = agent.updated
    assert node == "tools"
    messages = values["messages"]
    assert len(messages) == 1
    assert isinstance(messages[0], ToolMessage)
    assert messages[0].tool_call_id == "call_pending"
    assert "interrupted" in messages[0].content.lower()


async def test_runtime_cancel_during_tool_repairs_state_for_next_turn(
    store: Store, manager: ExtensionManager, workspace: Path, monkeypatch
) -> None:
    tool_started = asyncio.Event()

    @tool
    async def slow_tool(text: str) -> str:
        """Wait until the run is cancelled."""
        tool_started.set()
        await asyncio.sleep(60)
        return text

    monkeypatch.setattr(runtime_module, "build_core_tools", lambda _ctx: [slow_tool])
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "slow_tool",
                        "args": {"text": "wait"},
                        "id": "call_slow",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="Recovered answer."),
        ],
        disable_streaming=True,
    )
    runtime = _runtime(store, manager, workspace, model)
    session = store.create_session()
    events: list[tuple[str, dict[str, Any]]] = []

    async def emit(event_type: str, payload: dict[str, Any]) -> None:
        events.append((event_type, payload))

    task = asyncio.create_task(
        runtime.run(
            session_id=session["id"],
            run_id="run-tool-cancel",
            user_text="First",
            emit=emit,
        )
    )
    await asyncio.wait_for(tool_started.wait(), timeout=5)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    else:
        raise AssertionError("cancelling the tool run should propagate CancelledError")

    run = store.get_run("run-tool-cancel")
    assert run is not None and run["status"] == "cancelled"
    assert any(kind == "run.cancelled" for kind, _payload in events)

    result = await asyncio.wait_for(
        runtime.run(
            session_id=session["id"],
            run_id="run-after-tool-cancel",
            user_text="Second",
            emit=emit,
        ),
        timeout=5,
    )
    assert result["status"] == "completed"
    second_call = model.seen_messages[1]
    assert any(
        isinstance(message, ToolMessage)
        and message.tool_call_id == "call_slow"
        and "interrupted" in message.content.lower()
        for message in second_call
    )
    assert any(
        isinstance(message, HumanMessage) and message.content == "Second"
        for message in second_call
    )


def test_system_prompt_tells_model_about_token_limits(workspace: Path) -> None:
    prompt = build_system_prompt(
        workspace,
        [],
        "workspace_write",
        max_output_tokens=2048,
        max_context_tokens=16000,
        input_token_budget=12928,
        compression_trigger_tokens=10000,
    )
    assert "Output limit: at most 2048 tokens" in prompt
    assert "Context window: 16000 tokens" in prompt
    assert "12928 tokens" in prompt
    assert "10000 tokens" in prompt
    assert "automatically calls the model to summarize" in prompt


async def test_runtime_auto_summarizes_when_near_context_limit(
    store: Store, manager: ExtensionManager, workspace: Path
) -> None:
    settings = SettingsManager(store)
    provider_id = settings.get_provider()["id"]
    settings.update_provider(
        provider_id,
        max_output_tokens=1024,
        max_context_tokens=2048,
    )
    model = SummaryAwareChatModel(
        answers=[f"Answer {index}." for index in range(8)],
        disable_streaming=True,
    )
    gpu = CountingGPUCoordinator()
    runtime = _runtime(store, manager, workspace, model, gpu=gpu)
    session = store.create_session()

    async def emit(event_type: str, payload: dict[str, Any]) -> None:
        return None

    long_text = "background " * 60
    for index in range(7):
        result = await runtime.run(
            session_id=session["id"],
            run_id=f"context-{index}",
            user_text=f"{long_text} question {index}",
            emit=emit,
        )
        assert result["status"] == "completed"
    assert any(
        isinstance(message, HumanMessage)
        and "summary of the conversation to date" in str(message.content)
        for messages in model.seen_messages
        for message in messages
    )
    assert model.summary_prompt_calls >= 1
    assert any(
        "Summary of earlier context." in str(message.content)
        for messages in model.seen_messages
        for message in messages
        if isinstance(message, HumanMessage)
    )
    assert gpu.acquires >= 8
    assert gpu.active == 0


async def test_runtime_model_calls_take_gpu_leases(
    store: Store, manager: ExtensionManager, workspace: Path, monkeypatch
) -> None:
    @tool
    async def loop_tool(value: str) -> str:
        """Return the provided value unchanged."""
        return value

    monkeypatch.setattr(runtime_module, "build_core_tools", lambda _ctx: [loop_tool])
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "loop_tool",
                        "args": {"value": "leased"},
                        "id": "lease_call",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="Finished while holding a lease for each model call."),
        ],
        disable_streaming=True,
    )
    gpu = CountingGPUCoordinator()
    runtime = _runtime(store, manager, workspace, model, gpu=gpu)
    session = store.create_session()

    async def emit(event_type: str, payload: dict[str, Any]) -> None:
        return None

    result = await runtime.run(
        session_id=session["id"],
        run_id="run-gpu-lease",
        user_text="Use the tool",
        emit=emit,
    )
    assert result["status"] == "completed"
    assert gpu.acquires == 2
    assert gpu.max_active == 1
    assert gpu.active == 0


async def test_runtime_auto_delivers_changed_workspace_files(
    store: Store, manager: ExtensionManager, workspace: Path
) -> None:
    (workspace / "keep.txt").write_text("untouched", encoding="utf-8")
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "write_file",
                        "args": {"path": "notes/result.md", "content": "# Result\n"},
                        "id": "call_result",
                        "type": "tool_call",
                    },
                    {
                        "name": "write_file",
                        "args": {
                            "path": "node_modules/noise/ignored.js",
                            "content": "noise",
                        },
                        "id": "call_noise",
                        "type": "tool_call",
                    },
                ],
            ),
            AIMessage(content="Saved notes/result.md."),
        ],
        disable_streaming=True,
    )
    runtime = _runtime(store, manager, workspace, model)
    session = store.create_session()
    events: list[tuple[str, dict[str, Any]]] = []

    async def emit(event_type: str, payload: dict[str, Any]) -> None:
        events.append((event_type, payload))

    result = await runtime.run(
        session_id=session["id"],
        run_id="run-deliverable",
        user_text="Write a result file",
        emit=emit,
    )
    assert result["status"] == "completed"
    messages = store.list_messages(session["id"])
    assistant = messages[-1]
    assert assistant["role"] == "assistant"
    assert assistant["run_id"] == "run-deliverable"
    assert [item["name"] for item in assistant["deliverables"]] == ["result.md"]
    deliverable = assistant["deliverables"][0]
    assert Path(deliverable["path"]) == (workspace / "notes" / "result.md").resolve()
    assert deliverable["kind"] == "text"
    assert deliverable["exists"] is True
    updates = [
        (index, payload)
        for index, (kind, payload) in enumerate(events)
        if kind == "deliverables.updated"
    ]
    assert updates
    assert [item["name"] for item in updates[-1][1]["deliverables"]] == ["result.md"]
    finish_index = next(
        index for index, (kind, _payload) in enumerate(events) if kind == "run.finished"
    )
    assert updates[-1][0] < finish_index


async def test_runtime_explicit_deliver_files_accepts_local_paths_anywhere(
    store: Store, manager: ExtensionManager, workspace: Path
) -> None:
    outside = workspace.parent / "outside-deliverable.txt"
    outside.write_text("outside", encoding="utf-8")
    directory = workspace.parent / "deliverable-directory"
    directory.mkdir()
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "deliver_files",
                        "args": {
                            "paths": [
                                str(outside),
                                str(directory),
                                str(workspace.parent / "missing-deliverable.txt"),
                            ]
                        },
                        "id": "call_deliver_files",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="Delivered the outside file."),
        ],
        disable_streaming=True,
    )
    runtime = _runtime(store, manager, workspace, model)
    session = store.create_session()
    events: list[tuple[str, dict[str, Any]]] = []

    async def emit(event_type: str, payload: dict[str, Any]) -> None:
        events.append((event_type, payload))

    result = await runtime.run(
        session_id=session["id"],
        run_id="run-explicit-deliverable",
        user_text="Deliver the local file outside the workspace",
        emit=emit,
    )
    assert result["status"] == "completed"
    assistant = store.list_messages(session["id"])[-1]
    assert [item["name"] for item in assistant["deliverables"]] == ["outside-deliverable.txt"]
    assert assistant["deliverables"][0]["path"] == str(outside.resolve())
    finished = next(
        payload
        for kind, payload in events
        if kind == "tool.finished" and payload.get("name") == "deliver_files"
    )
    output = json.loads(finished["output"])
    assert output["delivered"][0]["path"] == str(outside.resolve())
    assert len(output["errors"]) == 2
    assert "not a regular file" in output["errors"][0]["error"].casefold()


async def test_runtime_allows_more_than_default_graph_steps(
    store: Store, manager: ExtensionManager, workspace: Path, monkeypatch
) -> None:
    @tool
    async def loop_tool(value: str) -> str:
        """Return the provided value unchanged."""
        return value

    monkeypatch.setattr(runtime_module, "build_core_tools", lambda _ctx: [loop_tool])
    responses = [
        AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "loop_tool",
                    "args": {"value": f"step {index}"},
                    "id": f"call_{index}",
                    "type": "tool_call",
                }
            ],
        )
        for index in range(15)
    ]
    responses.append(AIMessage(content="Finished after many tool steps."))
    model = ScriptedChatModel(responses=responses, disable_streaming=True)
    runtime = _runtime(store, manager, workspace, model)
    session = store.create_session()
    events: list[tuple[str, dict[str, Any]]] = []

    async def emit(event_type: str, payload: dict[str, Any]) -> None:
        events.append((event_type, payload))

    result = await runtime.run(
        session_id=session["id"],
        run_id="run-many-tools",
        user_text="Use the tool repeatedly",
        emit=emit,
    )
    assert result["status"] == "completed"
    assert sum(1 for kind, _payload in events if kind == "tool.finished") == 15


async def test_runtime_reports_graph_step_limit_with_clear_message(
    store: Store, manager: ExtensionManager, workspace: Path, monkeypatch
) -> None:
    @tool
    async def loop_tool(value: str) -> str:
        """Return the provided value unchanged."""
        return value

    monkeypatch.setattr(runtime_module, "build_core_tools", lambda _ctx: [loop_tool])
    monkeypatch.setattr(runtime_module, "AGENT_RECURSION_LIMIT", 5)
    responses = [
        AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "loop_tool",
                    "args": {"value": f"step {index}"},
                    "id": f"limit_call_{index}",
                    "type": "tool_call",
                }
            ],
        )
        for index in range(10)
    ]
    model = ScriptedChatModel(responses=responses, disable_streaming=True)
    runtime = _runtime(store, manager, workspace, model)
    session = store.create_session()
    events: list[tuple[str, dict[str, Any]]] = []

    async def emit(event_type: str, payload: dict[str, Any]) -> None:
        events.append((event_type, payload))

    result = await runtime.run(
        session_id=session["id"],
        run_id="run-step-limit",
        user_text="Keep using the tool",
        emit=emit,
    )
    assert result["status"] == "failed"
    assert "最大步骤限制（5）" in str(result["error"])
    assert any(
        kind == "run.failed" and "最大步骤限制" in str(payload.get("error"))
        for kind, payload in events
    )


async def test_runtime_graph_limit_repairs_pending_tool_call_for_follow_up(
    store: Store, manager: ExtensionManager, workspace: Path, monkeypatch
) -> None:
    @tool
    async def loop_tool(value: str) -> str:
        """Return the provided value unchanged."""
        return value

    monkeypatch.setattr(runtime_module, "build_core_tools", lambda _ctx: [loop_tool])
    monkeypatch.setattr(runtime_module, "AGENT_RECURSION_LIMIT", 5)
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "loop_tool",
                        "args": {"value": f"step {index}"},
                        "id": f"limit_followup_{index}",
                        "type": "tool_call",
                    }
                ],
            )
            for index in range(10)
        ],
        disable_streaming=True,
    )
    runtime = _runtime(store, manager, workspace, model)
    session = store.create_session()

    async def emit(_event_type: str, _payload: dict[str, Any]) -> None:
        return None

    first = await runtime.run(
        session_id=session["id"],
        run_id="run-limit-before-repair",
        user_text="Loop first",
        emit=emit,
    )
    assert first["status"] == "failed"
    model.responses[:] = [AIMessage(content="Recovered after step limit.")]
    model.index = 0
    second = await asyncio.wait_for(
        runtime.run(
            session_id=session["id"],
            run_id="run-limit-after-repair",
            user_text="Continue",
            emit=emit,
        ),
        timeout=5,
    )
    assert second["status"] == "completed"
    seen = model.seen_messages[-1]
    answered = {getattr(message, "tool_call_id", None) for message in seen if message.type == "tool"}
    pending = {
        call["id"]
        for message in seen
        if isinstance(message, AIMessage)
        for call in (message.tool_calls or [])
        if call.get("id") not in answered
    }
    assert pending == set()
    assert any(
        "Execution was interrupted" in str(message.content)
        for message in seen
        if isinstance(message, ToolMessage)
    )


async def test_runtime_late_cancel_during_plugin_close_still_finalizes_state(
    store: Store, manager: ExtensionManager, workspace: Path, monkeypatch
) -> None:
    gate = asyncio.Event()
    release = asyncio.Event()

    class BlockingCloseSession:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def close(self) -> None:
            gate.set()
            await release.wait()

    monkeypatch.setattr(runtime_module, "PluginToolSession", BlockingCloseSession)
    model = ScriptedChatModel(
        responses=[AIMessage(content="Finished answer.")], disable_streaming=True
    )
    runtime = _runtime(store, manager, workspace, model)
    session = store.create_session()
    events: list[tuple[str, dict[str, Any]]] = []

    async def emit(event_type: str, payload: dict[str, Any]) -> None:
        events.append((event_type, payload))

    task = asyncio.create_task(
        runtime.run(
            session_id=session["id"],
            run_id="run-late-cancel",
            user_text="Answer only",
            emit=emit,
        )
    )
    await asyncio.wait_for(gate.wait(), timeout=3)
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    release.set()
    result = await asyncio.wait_for(task, timeout=5)

    assert result["status"] == "completed"
    run = store.get_run("run-late-cancel")
    assert run is not None and run["status"] == "completed"
    assert run["finished_at"] is not None
    assert session["id"] not in runtime._active_sessions
    assert any(kind == "run.finished" for kind, _payload in events)
    messages = store.list_messages(session["id"])
    assert any(message["role"] == "assistant" for message in messages)
