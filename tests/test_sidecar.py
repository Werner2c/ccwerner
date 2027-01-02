from __future__ import annotations

import asyncio
import io
import json
import os
import sys
import zipfile
from pathlib import Path
from typing import Any

from ccwerner.core.approvals import ApprovalDecision, ApprovalRequest
from ccwerner.core.storage import Store
from ccwerner.sidecar.server import SidecarServer


class RPCClient:
    def __init__(self, process: asyncio.subprocess.Process):
        self.process = process
        self._id = 0
        self.events: list[dict[str, Any]] = []

    async def _write(self, message: dict[str, Any]) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))
        await self.process.stdin.drain()

    async def _read(self) -> dict[str, Any]:
        assert self.process.stdout is not None
        raw = await asyncio.wait_for(self.process.stdout.readline(), timeout=30)
        if not raw:
            raise RuntimeError("sidecar closed stdout")
        return json.loads(raw.decode("utf-8"))

    async def request(self, method: str, params: dict[str, Any] | None = None) -> Any:
        self._id += 1
        request_id = self._id
        await self._write(
            {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}}
        )
        while True:
            message = await self._read()
            if "method" in message and message["method"] == "event":
                self.events.append(message["params"])
                continue
            if message.get("id") == request_id:
                if "error" in message:
                    raise RuntimeError(message["error"].get("message") or "RPC error")
                return message.get("result")


async def test_sidecar_rpc_roundtrip(
    tmp_path: Path, example_extensions: Path, make_extension_zip
) -> None:
    data_dir = tmp_path / "data"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    env = os.environ.copy()
    env.update({"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"})
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "ccwerner.sidecar",
        "--data-dir",
        str(data_dir),
        "--workspace",
        str(workspace),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
        limit=4 * 1024 * 1024,
    )
    client = RPCClient(process)
    try:
        hello = await client.request("system.hello")
        assert hello["version"] == "0.2.0"
        assert Path(hello["workspace"]) == workspace.resolve()
        exported = await client.request("diagnostics.export")
        assert Path(exported["path"]).is_file()
        with zipfile.ZipFile(exported["path"]) as archive:
            assert "manifest.json" in archive.namelist()
            assert "logs/sidecar.log" in " ".join(archive.namelist())
            assert "app.sqlite" not in " ".join(archive.namelist())

        langchain = await client.request(
            "settings.set",
            {
                "langchain": {
                    "stream_chunk_timeout": 0,
                    "timeout": 180,
                    "max_retries": 3,
                    "stream_usage": True,
                }
            },
        )
        assert langchain["langchain"] == {
            "stream_chunk_timeout": 0.0,
            "timeout": 180.0,
            "max_retries": 3,
            "stream_usage": True,
        }
        assert (await client.request("settings.get"))["langchain"] == langchain["langchain"]

        session = await client.request("sessions.create", {"title": "RPC test"})
        assert session["title"] == "RPC test"

        extension_zip = make_extension_zip(example_extensions / "workspace-notes")
        inspection = await client.request("extensions.inspect", {"path": str(extension_zip)})
        granted = [{"id": p["id"], "scope": p["scope"]} for p in inspection["permissions"]]

        try:
            await client.request(
                "extensions.install", {"path": str(extension_zip), "granted_permissions": []}
            )
            raise AssertionError("install without consent should fail")
        except RuntimeError as exc:
            assert "consent" in str(exc).lower() or "not confirmed" in str(exc).lower()

        installed = await client.request(
            "extensions.install", {"path": str(extension_zip), "granted_permissions": granted}
        )
        assert installed["enabled"] is True and installed["status"] == "verified"
        assert any(e.get("type") == "extension.changed" for e in client.events)

        extensions = await client.request("extensions.list")
        assert {p["id"] for p in extensions} == {
            "plugin-create",
            "skill-create",
            "workspace-notes",
        }
        tools = await client.request("tools.list")
        assert "workspace-notes__create_note" in [t["name"] for t in tools["plugin"]]
        core_names = {tool["name"] for tool in tools["core"]}
        assert "deliver_files" in core_names
        assert {"load_skill", "read_skill_resource"} <= core_names

        try:
            await client.request("chat.send", {"session_id": session["id"], "text": ""})
            raise AssertionError("empty chat text should fail validation")
        except RuntimeError:
            pass

        try:
            await client.request("does.not.exist")
            raise AssertionError("unknown method should fail")
        except RuntimeError as exc:
            assert "Unknown method" in str(exc)

        disabled = await client.request("extensions.disable", {"extension_id": "workspace-notes"})
        assert disabled["enabled"] is False
        removed = await client.request("extensions.uninstall", {"extension_id": "workspace-notes"})
        assert removed["id"] == "workspace-notes"
    finally:
        if process.stdin is not None:
            process.stdin.close()
        try:
            await asyncio.wait_for(process.wait(), timeout=15)
        except TimeoutError:
            process.kill()
            await process.wait()
    stderr = (await process.stderr.read()).decode("utf-8", errors="replace") if process.stderr else ""
    assert process.returncode == 0, stderr


async def test_server_initiated_request_roundtrip(tmp_path: Path) -> None:
    output = io.StringIO()
    server = SidecarServer(
        data_dir=tmp_path / "data",
        workspace=tmp_path,
        stdin=io.StringIO(),
        stdout=output,
    )
    request = ApprovalRequest(
        session_id="s1",
        kind="plugin",
        extension_id="demo",
        extension_version="1.0.0",
        permission="fs.write",
        scope="workspace",
        risk="medium",
        reason="test",
        summary="write demo",
    )
    task = asyncio.create_task(server.request(request))
    for _ in range(50):
        if output.getvalue():
            break
        await asyncio.sleep(0.01)
    out_message = json.loads(output.getvalue().splitlines()[0])
    assert out_message["method"] == "approval.request"
    assert out_message["params"]["permission"] == "fs.write"

    await server._handle_line(
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": out_message["id"],
                "result": {"decision": "allow_session"},
            }
        )
    )
    decision = await asyncio.wait_for(task, timeout=5)
    assert decision is ApprovalDecision.allow_session
    await server.shutdown()


async def test_chat_cancel_cancels_active_session_run(tmp_path: Path) -> None:
    server = SidecarServer(
        data_dir=tmp_path / "data",
        workspace=tmp_path,
        stdin=io.StringIO(),
        stdout=io.StringIO(),
    )
    started = asyncio.Event()

    async def slow_run(**_kwargs: Any) -> dict[str, Any]:
        started.set()
        await asyncio.sleep(60)
        return {}

    server.runtime.run = slow_run  # type: ignore[method-assign]
    session = server.store.create_session()
    await server._rpc_chat_send({"session_id": session["id"], "text": "hello"})
    await asyncio.wait_for(started.wait(), timeout=5)
    cancelled = await server._rpc_chat_cancel({"session_id": session["id"]})
    assert cancelled == {"session_id": session["id"], "cancelled": True}
    for _ in range(100):
        if not server._run_tasks:
            break
        await asyncio.sleep(0.01)
    assert not server._run_tasks
    again = await server._rpc_chat_cancel({"session_id": session["id"]})
    assert again["cancelled"] is False
    await server.shutdown()


async def test_sidecar_recovers_stale_running_runs_on_startup(tmp_path: Path) -> None:
    store = Store(tmp_path / "data")
    session = store.create_session()
    store.create_run("stale-run", session["id"])
    server = SidecarServer(
        data_dir=tmp_path / "data",
        workspace=tmp_path,
        stdin=io.StringIO(),
        stdout=io.StringIO(),
    )
    try:
        stale = next(run for run in server.store.list_runs() if run["id"] == "stale-run")
        assert stale["status"] == "failed"
        assert stale["finished_at"] is not None
        assert "应用上次关闭时运行被中断" in stale["error"]
        assert server.store.recover_interrupted_runs() == 0
    finally:
        await server.shutdown()


async def test_sidecar_output_survives_non_ascii_console_encoding(tmp_path: Path) -> None:
    output = io.StringIO()
    server = SidecarServer(
        data_dir=tmp_path / "data",
        workspace=tmp_path,
        stdin=io.StringIO(),
        stdout=output,
    )
    await server._send({"jsonrpc": "2.0", "id": 1, "result": {"text": "你好 👋"}})
    line = output.getvalue().strip()
    assert line.isascii()
    assert json.loads(line)["result"]["text"] == "你好 👋"
    await server.shutdown()


async def test_sidecar_utf8_over_gbk_stdio(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    env = os.environ.copy()
    env.update({"PYTHONUTF8": "0", "PYTHONIOENCODING": "gbk", "PYTHONUNBUFFERED": "1"})
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "ccwerner.sidecar",
        "--data-dir",
        str(data_dir),
        "--workspace",
        str(workspace),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    client = RPCClient(process)
    try:
        created = await client.request("sessions.create", {"title": "你好 👋"})
        assert created["title"] == "你好 👋"
        sessions = await client.request("sessions.list")
        assert sessions[0]["title"] == "你好 👋"
        detail = await client.request("sessions.get", {"session_id": created["id"]})
        assert detail["messages"] == []
    finally:
        if process.stdin is not None:
            process.stdin.close()
        try:
            await asyncio.wait_for(process.wait(), timeout=15)
        except TimeoutError:
            process.kill()
            await process.wait()
    stderr = (await process.stderr.read()).decode("utf-8", errors="replace") if process.stderr else ""
    assert process.returncode == 0, stderr
