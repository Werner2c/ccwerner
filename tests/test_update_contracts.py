from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from ccwerner.core.approvals import ApprovalDecision, AutoApprover
from ccwerner.core.attachments import add_attachment
from ccwerner.core.diagnostics import configure_file_logging, read_run_tools
from ccwerner.core.runtime import AgentRuntime
from ccwerner.core.settings import SettingsManager
from ccwerner.core.skills import SkillRegistry
from ccwerner.core.storage import Store
from ccwerner.core.tools import (
    ToolContext,
    _glob_files,
    _job_kill,
    _job_output,
    _list_directory,
    _python_execute,
    _read_file,
    build_core_tools,
)
from ccwerner.extensions.manager import ExtensionManager


class ScriptedChatModel(BaseChatModel):
    responses: list[AIMessage]
    index: int = 0
    seen_messages: list[list[Any]] = []
    disable_streaming: bool = True

    @property
    def _llm_type(self) -> str:
        return "update-contract-scripted-model"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "ScriptedChatModel":
        return self

    def _generate(self, messages: list[BaseMessage], **kwargs: Any) -> ChatResult:
        self.seen_messages.append(list(messages))
        if self.index >= len(self.responses):
            raise RuntimeError("scripted model ran out of responses")
        message = self.responses[self.index]
        self.index += 1
        return ChatResult(generations=[ChatGeneration(message=message)])

    async def _agenerate(self, messages: list[BaseMessage], **kwargs: Any) -> ChatResult:
        return self._generate(messages)


def _runtime(
    store: Store,
    manager: ExtensionManager,
    workspace: Path,
    model: ScriptedChatModel,
    approver: Any = None,
) -> AgentRuntime:
    return AgentRuntime(
        store=store,
        settings=SettingsManager(store),
        manager=manager,
        workspace=workspace,
        approver=approver or AutoApprover(ApprovalDecision.allow_once),
        model=model,
    )


def _png(width: int = 8, height: int = 6, color: tuple[int, int, int] = (30, 90, 180)) -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buffer, format="PNG")
    return buffer.getvalue()


def _list_content_blocks(model: ScriptedChatModel) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    for request in model.seen_messages:
        for message in request:
            content = getattr(message, "content", None)
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict):
                        blocks.append(block)
    return blocks


async def test_attachment_path_is_first_class_and_image_bytes_never_checkpoint(
    store: Store, manager: ExtensionManager, workspace: Path
) -> None:
    session = store.create_session("attachment runtime", workspace=str(workspace))
    image = add_attachment(
        store,
        store.data_dir,
        session_id=session["id"],
        name="截图 evidence.png",
        data_base64=base64.b64encode(_png()).decode("ascii"),
    )
    note = add_attachment(
        store,
        store.data_dir,
        session_id=session["id"],
        name="notes.txt",
        data_base64=base64.b64encode(("UNIQUE_NOTE_" * 400).encode()).decode(),
    )
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "get_attachment_info",
                        "args": {"attachment_id": image["id"]},
                        "id": "call_info",
                        "type": "tool_call",
                    },
                    {
                        "name": "read_image",
                        "args": {"attachment_id": image["id"]},
                        "id": "call_read_image",
                        "type": "tool_call",
                    },
                ],
            ),
            AIMessage(content="I inspected the attached image and notes path."),
        ]
    )
    runtime = _runtime(store, manager, workspace, model)
    events: list[tuple[str, dict[str, Any]]] = []

    async def emit(kind: str, payload: dict[str, Any]) -> None:
        events.append((kind, payload))

    result = await runtime.run(
        session_id=session["id"],
        run_id="run-attachment",
        user_text="Read the attachment",
        emit=emit,
        attachment_ids=[image["id"], note["id"]],
    )
    assert result["status"] == "completed"
    mirror = workspace / image["mirror_path"]
    note_mirror = workspace / note["mirror_path"]
    assert mirror.is_file() and note_mirror.is_file()
    assert not any((workspace / ".ccwerner").glob("**/README.md"))
    # Workspace deliverables exclude the reserved attachment mirror tree.
    assert store.list_deliverables(session["id"]) == []
    # The durable first model request is text-only until the outgoing request projection.
    first_request = model.seen_messages[0]
    assert isinstance(first_request[-1].content, list) or "data:image" in str(first_request[-1].content)
    image_blocks = [b for b in _list_content_blocks(model) if b.get("type") == "image_url"]
    assert len(image_blocks) >= 2  # initial user image + read_image on the following model call
    assert all(b["image_url"]["url"].startswith("data:image/png;base64,") for b in image_blocks)
    tool_text = "\n".join(
        str(getattr(message, "content", ""))
        for request in model.seen_messages
        for message in request
        if getattr(message, "type", "") == "tool"
    )
    assert image["id"] in tool_text and ".ccwerner/attachments/" in tool_text
    assert "UNIQUE_NOTE_" not in str(first_request[-1].content)  # body remains on disk

    started = [payload for kind, payload in events if kind == "tool.started"]
    finished = [payload for kind, payload in events if kind == "tool.finished"]
    assert [item["tool_call_id"] for item in started] == ["call_info", "call_read_image"]
    assert {item["tool_call_id"] for item in finished} == {"call_info", "call_read_image"}
    assert all(item["is_error"] is False for item in finished)
    assert all(isinstance(item["duration_ms"], int) for item in finished)

    for path in (
        store.data_dir / "checkpoints.sqlite",
        store.data_dir / "checkpoints.sqlite-wal",
    ):
        if path.exists():
            raw = path.read_bytes()
            assert b"data:image" not in raw
            assert b";base64," not in raw
    trace = (store.data_dir / "runs" / "run-attachment.jsonl").read_text(encoding="utf-8")
    assert "data:image" not in trace and "base64," not in trace
    records = read_run_tools(store.data_dir, "run-attachment")
    assert [r["model_tool_call_id"] for r in records] == ["call_info", "call_read_image"]
    assert all(r["status"] == "ok" and r["output_bytes"] > 0 for r in records)
    await runtime.shutdown()


async def test_tool_spill_is_bounded_but_full_output_is_recoverable(
    store: Store, manager: ExtensionManager, workspace: Path
) -> None:
    big = "BEGIN_" + ("A" * 12000) + "UNIQUE_CENTER_9f3a" + ("B" * 12000) + "_END"
    code = (
        "print('BEGIN_' + 'A' * 12000 + 'UNIQUE_CENTER_9f3a' + 'B' * 12000 + '_END', end='')"
    )
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                            "name": "python_execute",
                            "args": {"code": code, "timeout_ms": 10000},
                        "id": "call_large",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="Done."),
        ]
    )
    runtime = _runtime(store, manager, workspace, model)
    session = store.create_session()
    events: list[tuple[str, dict[str, Any]]] = []

    async def emit(kind: str, payload: dict[str, Any]) -> None:
        events.append((kind, payload))

    result = await runtime.run(
        session_id=session["id"], run_id="run-spill", user_text="Read large", emit=emit
    )
    assert result["status"] == "completed"
    finished = next(p for kind, p in events if kind == "tool.finished")
    payload = json.loads(finished["output"])
    assert payload["truncated"] is True and payload["ok"] is True
    assert "spill_path" in payload and "head" in payload and "tail" in payload
    assert len(finished["output"]) <= 8192
    spill = Path(payload["spill_path"])
    assert spill.is_file()
    assert str(spill).replace("\\", "/").endswith("tool-results/run-spill/call_large.txt")
    raw = spill.read_text(encoding="utf-8")
    parsed = json.loads(raw)
    assert parsed["ok"] is True and parsed["exit_code"] == 0
    assert parsed["stdout"] == big
    records = read_run_tools(store.data_dir, "run-spill")
    assert records[0]["model_tool_call_id"] == "call_large"
    assert records[0]["truncated"] is True and records[0]["output_bytes"] > 8192
    assert records[0]["spill_path"] == payload["spill_path"]
    assert records[0]["returned_chars"] == len(finished["output"])
    recovery_ctx = SimpleNamespace(workspace=workspace, allow_outside_workspace=True)
    recovered = ""
    char_offset = 0
    for _ in range(30):
        piece = await _read_file(
            recovery_ctx, str(spill), char_offset=char_offset, max_chars=3500
        )
        assert len(json.dumps(piece, ensure_ascii=False)) <= 8192
        recovered += piece["content"].split("\n\n[truncated", 1)[0]
        if not piece["truncated"]:
            break
        char_offset = piece["next_char_offset"]
        assert char_offset > 0
    assert recovered == raw
    assert "UNIQUE_CENTER_9f3a" in recovered
    # The active checkpoint state only receives the bounded preview, never the
    # full middle; exact raw output lives in the dedicated spill file.
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    async with AsyncSqliteSaver.from_conn_string(
        str(store.data_dir / "checkpoints.sqlite")
    ) as saver:
        snapshot = await saver.aget_tuple({"configurable": {"thread_id": session["id"]}})
        tool_messages = [
            message
            for message in snapshot.checkpoint["channel_values"]["messages"]
            if getattr(message, "type", "") == "tool"
        ]
        assert len(tool_messages) == 1
        durable_tool = tool_messages[0].content
        assert len(durable_tool) <= 8192
        assert "UNIQUE_CENTER_9f3a" not in durable_tool
        assert "A" * 5000 not in durable_tool
        assert json.loads(durable_tool)["truncated"] is True
    await runtime.shutdown()


async def test_runtime_marks_nonzero_shell_error_and_full_access_still_asks(
    store: Store, manager: ExtensionManager, workspace: Path
) -> None:
    command = (
        "& 'ccwerner-missing-command-for-test-xyz'"
        if os.name == "nt"
        else "ccwerner-missing-command-for-test-xyz"
    )
    approver = AutoApprover(ApprovalDecision.allow_session)
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "run_shell",
                        "args": {"command": command, "timeout_ms": 5000},
                        "id": "call_bad_shell",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="The command did not exist."),
        ]
    )
    runtime = _runtime(store, manager, workspace, model, approver)
    session = store.create_session(permission_mode="full_access")
    events: list[tuple[str, dict[str, Any]]] = []

    async def emit(kind: str, payload: dict[str, Any]) -> None:
        events.append((kind, payload))

    result = await runtime.run(
        session_id=session["id"], run_id="run-error", user_text="Run missing", emit=emit
    )
    assert result["status"] == "completed"
    finished = next(p for kind, p in events if kind == "tool.finished")
    payload = json.loads(finished["output"])
    assert finished["is_error"] is True
    assert finished["error_code"] == "COMMAND_NOT_FOUND"
    assert finished["status"] == "error"
    assert finished["tool_call_id"] == "call_bad_shell"
    assert payload["ok"] is False and payload["exit_code"] != 0
    assert payload["hint"] and payload["retryable"] is True
    # High-risk shell is a one-time escalation even in full_access and never cached.
    assert len(approver.requests) == 1
    assert approver.requests[0].permission == "shell.exec"
    audit = [a for a in store.list_audit() if a["run_id"] == "run-error"]
    assert any(a["permission"] == "shell.exec" and a["decision"] == "allowed:once" for a in audit)
    assert not any(a["decision"] == "allowed:full_access" for a in audit)
    record = read_run_tools(store.data_dir, "run-error")[0]
    assert record["error_code"] == "COMMAND_NOT_FOUND" and record["is_error"] is True
    await runtime.shutdown()


async def test_glob_10000_files_bounded_sorted_and_pageable(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    folder = workspace / "many"
    folder.mkdir()
    base = time.time_ns() - 20_000_000_000
    for i in range(10_000):
        path = folder / f"asset-{i:05d}.png"
        path.write_bytes(b"")
        stamp = base + i * 1_000_000
        os.utime(path, ns=(stamp, stamp))
    ctx = SimpleNamespace(workspace=workspace, allow_outside_workspace=False)
    first = await _glob_files(ctx, "**/*.png", "many")
    assert first["total_matches"] == 10_000
    assert len(first["matches"]) == 100 and first["truncated"] is True
    assert first["offset"] == 0 and first["next_offset"] == 100
    stamps = [m["mtime_ns"] for m in first["matches"]]
    assert stamps == sorted(stamps, reverse=True)
    assert first["matches"][0]["path"].endswith("asset-09999.png")
    last = await _glob_files(ctx, "*.png", "many", offset=9990, max_results=100)
    assert len(last["matches"]) == 10 and last["truncated"] is False
    assert last["offset"] == 9990 and last["next_offset"] is None


async def test_directory_and_read_file_pagination(workspace: Path) -> None:
    for i in range(130):
        (workspace / f"item-{i:03d}.txt").write_text("x", encoding="utf-8")
    ctx = SimpleNamespace(workspace=workspace, allow_outside_workspace=False)
    first = await _list_directory(ctx)
    assert len(first["entries"]) == 100 and first["truncated"] is True
    assert first["next_offset"] == 100
    second = await _list_directory(ctx, offset=first["next_offset"])
    assert second["entries"] and len(second["entries"]) == 30
    assert second["truncated"] is False and second["next_offset"] is None
    long_file = workspace / "long.txt"
    long_file.write_text("\n".join(f"line-{i:05d}-" + "z" * 100 for i in range(2500)), encoding="utf-8")
    page = await _read_file(ctx, "long.txt")
    assert page["truncated"] is True and page["next_start_line"] > 1
    assert f"start_line={page['next_start_line']}" in page["content"]
    following = await _read_file(ctx, "long.txt", start_line=page["next_start_line"])
    assert following["start_line"] == page["next_start_line"]
    assert following["content"]


async def test_attachment_tools_and_job_tools_are_exposed(
    store: Store, workspace: Path, manager: ExtensionManager
) -> None:
    session = store.create_session(workspace=str(workspace))
    meta = add_attachment(
        store,
        store.data_dir,
        session_id=session["id"],
        name="pixel.png",
        data_base64=base64.b64encode(_png(3, 2)).decode(),
    )
    ctx = ToolContext(
        workspace=workspace,
        policy=SimpleNamespace(),  # type: ignore[arg-type]
        session_id=session["id"],
        skills=SkillRegistry(manager),
        store=store,
        data_dir=store.data_dir,
    )
    tools = {tool.name: tool for tool in build_core_tools(ctx)}
    for name in ("glob_files", "grep_files", "get_attachment_info", "read_image", "job_output", "job_kill"):
        assert name in tools
    assert "search_files" not in tools
    info = json.loads(await tools["get_attachment_info"].ainvoke({"attachment_id": meta["id"]}))
    assert info["ok"] is True and info["width"] == 3 and info["height"] == 2
    assert info["path"].startswith(".ccwerner/attachments/")
    assert Path(info["absolute_path"]).is_file()
    image = json.loads(await tools["read_image"].ainvoke({"attachment_id": meta["id"]}))
    assert image["ok"] is True and image["__ccwerner_image_ref__"].startswith("[[ccwerner-image-ref:")
    other = store.create_session(workspace=str(workspace))
    denied = json.loads(await tools["read_image"].ainvoke({"attachment_id": meta["id"]}))
    third_ctx = ToolContext(
        workspace=workspace,
        policy=SimpleNamespace(),  # type: ignore[arg-type]
        session_id=other["id"],
        skills=SkillRegistry(manager),
        store=store,
        data_dir=store.data_dir,
    )
    third = {tool.name: tool for tool in build_core_tools(third_ctx)}
    foreign = json.loads(await third["read_image"].ainvoke({"attachment_id": meta["id"]}))
    assert foreign["ok"] is False and foreign["error_code"] == "ATTACHMENT_NOT_FOUND"
    assert denied["ok"] is True  # same-session read is allowed


async def test_job_tools_drive_persistent_manager(tmp_path: Path) -> None:
    from ccwerner.core.jobs import JobManager

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    manager = JobManager()
    ctx = ToolContext(
        workspace=workspace,
        policy=SimpleNamespace(),
        session_id="s",
        skills=SimpleNamespace(),  # type: ignore[arg-type]
        jobs=manager,
    )
    try:
        async def allow(**_kwargs: Any) -> None:
            return None

        ctx.policy.authorize_builtin = allow  # type: ignore[attr-defined]
        started = await _python_execute(
            ctx,
            "import time; print('started', flush=True); time.sleep(60)",
            timeout_ms=250,
        )
        assert started["error_code"] == "TIMEOUT" and started["status"] == "running"
        job_id = started["job_id"]
        assert manager.get(job_id) is not None
        await asyncio.sleep(0.15)
        page = await _job_output(ctx, job_id, max_chars=500)
        assert page["ok"] is True and page["status"] == "running"
        killed = await _job_kill(ctx, job_id)
        assert killed["status"] == "cancelled" and killed["error_code"] == "CANCELLED"
        missing = await _job_output(ctx, "job-not-there")
        assert missing["ok"] is False and missing["error_code"] == "JOB_NOT_FOUND"
    finally:
        await manager.shutdown()


def test_rotating_log_and_redacted_diagnostics_export(tmp_path: Path) -> None:
    import logging
    import zipfile

    from ccwerner.core.diagnostics import RunObserver, export_diagnostics

    configure_file_logging(tmp_path)
    logging.getLogger("ccwerner.test").info("sidecar test marker")
    observer = RunObserver(tmp_path, "run/unsafe:name", "session")
    observer.run_started(permission_mode="workspace_write", attachment_ids=[])
    observer.tool_started("call-1", "read_image", {"data": "data:image/png;base64," + "A" * 300})
    record = observer.tool_finished(
        call_id="call-1",
        name="read_image",
        raw_text=json.dumps({"ok": True, "attachment_id": "abc"}),
        args={"data": "data:image/png;base64," + "A" * 300},
    )
    assert record["status"] == "ok" and record["duration_ms"] >= 0
    observer.run_finished(status="completed", tool_calls=1, error=None)
    run_file = tmp_path / "runs" / "run_unsafe_name.jsonl"
    assert run_file.is_file()
    trace = run_file.read_text(encoding="utf-8")
    assert "data:image" not in trace and "base64," not in trace
    assert "data-url-redacted" in trace
    exported = export_diagnostics(tmp_path)
    assert Path(exported["path"]).is_file() and exported["file_count"] >= 2
    with zipfile.ZipFile(exported["path"]) as archive:
        names = set(archive.namelist())
        assert {"logs/sidecar.log", "runs/run_unsafe_name.jsonl", "manifest.json"} <= names
        manifest = json.loads(archive.read("manifest.json"))
        assert any("checkpoints.sqlite" in item for item in manifest["excluded"])
        all_names = " ".join(names)
        assert "app.sqlite" not in all_names and "attachment" not in all_names


def test_legacy_checkpoint_slimming_requires_apply_backs_up_and_keeps_messages(
    tmp_path: Path,
) -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "ccwerner_slim_checkpoints", Path(__file__).resolve().parents[1] / "scripts" / "slim_checkpoints.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    import sys

    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    store = Store(tmp_path)
    finished = store.create_session("finished old chat")
    active = store.create_session("currently running")
    store.add_message(finished["id"], "user", "UI transcript stays")
    store.create_run("done-old", finished["id"])
    store.finish_run("done-old", "completed")
    store.create_run("still-running", active["id"])
    checkpoint_db = tmp_path / "checkpoints.sqlite"
    with sqlite3.connect(checkpoint_db) as conn:
        conn.execute(
            "CREATE TABLE checkpoints (thread_id TEXT NOT NULL, checkpoint_ns TEXT NOT NULL DEFAULT '', "
            "checkpoint_id TEXT NOT NULL, parent_checkpoint_id TEXT, type TEXT, checkpoint BLOB, metadata BLOB, "
            "PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id))"
        )
        conn.execute(
            "CREATE TABLE writes (thread_id TEXT NOT NULL, checkpoint_ns TEXT NOT NULL DEFAULT '', "
            "checkpoint_id TEXT NOT NULL, task_id TEXT NOT NULL, task_path TEXT NOT NULL DEFAULT '', "
            "idx INTEGER NOT NULL, channel TEXT NOT NULL, type TEXT, value BLOB, "
            "PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id, task_id, idx))"
        )
        blob = b"legacy-inline-image-payload-" * 20_000
        for sid in (finished["id"], active["id"]):
            conn.execute(
                "INSERT INTO checkpoints(thread_id, checkpoint_id, type, checkpoint, metadata) VALUES(?,?,?,?,?)",
                (sid, "cp-1", "msgpack", blob, b"meta"),
            )
            conn.execute(
                "INSERT INTO writes(thread_id, checkpoint_id, task_id, idx, channel, type, value) VALUES(?,?,?,?,?,?,?)",
                (sid, "cp-1", "task-1", 0, "messages", "msgpack", blob),
            )
    candidates = module.inspect_candidates(
        store, checkpoint_db, session_ids=None, before=None
    )
    assert [c.session_id for c in candidates] == [finished["id"]]
    assert candidates[0].checkpoints == 1 and candidates[0].checkpoint_bytes > 500_000
    dry = module.prune(tmp_path, candidates, apply=False)
    assert dry["applied"] is False
    size_before = checkpoint_db.stat().st_size
    with sqlite3.connect(checkpoint_db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM checkpoints").fetchone()[0] == 2
    applied = module.prune(tmp_path, candidates, apply=True)
    assert applied["applied"] is True
    backup = Path(str(applied["backup"]))
    assert backup.is_file()
    with sqlite3.connect(backup) as conn:
        assert conn.execute("SELECT COUNT(*) FROM checkpoints WHERE thread_id=?", (finished["id"],)).fetchone()[0] == 1
    with sqlite3.connect(checkpoint_db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM checkpoints WHERE thread_id=?", (finished["id"],)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM writes WHERE thread_id=?", (finished["id"],)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM checkpoints WHERE thread_id=?", (active["id"],)).fetchone()[0] == 1
    assert any(m["content"] == "UI transcript stays" for m in store.list_messages(finished["id"]))
    # The active session's checkpoint + write rows remain; the finished
    # session's much larger pair is gone and VACUUM returns its pages.
    assert checkpoint_db.stat().st_size < size_before * 0.65
