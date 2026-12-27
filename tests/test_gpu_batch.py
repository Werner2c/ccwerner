from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from ccwerner.core.gpu_coordinator import GPUCoordinationError, LocalGPUCoordinator
from ccwerner.extensions.plugin_runtime import _plugin_tool_timeout

_IDLE_VRAM = 64 * 1024 * 1024
_LOADED_VRAM = 6 * 1024 * 1024 * 1024


class FakeBatchLocalServices:
    def __init__(self, *, fail_index: int | None = None) -> None:
        self.token = "fake-token"
        self.state = "ready"
        self.active_config: dict[str, Any] | None = {
            "schema_version": 1,
            "parameters": {"Backend": "polystrata", "Port": 18200, "Model": "fake.gguf"},
        }
        self.fail_index = fail_index
        self.events: list[str] = []
        self.stop_calls = 0
        self.start_calls = 0
        self.free_calls = 0
        self.cancel_calls: list[str] = []
        self.workflows: list[dict[str, Any]] = []
        self.prompt_ids: list[str] = []
        self.index_by_id: dict[str, int] = {}
        self.pending: list[str] = []
        self.running: str | None = None
        self.completed: dict[str, dict[str, Any]] = {}
        self.comfy_loaded = False

    def status(self) -> dict[str, Any]:
        ready = self.state == "ready"
        return {
            "state": self.state,
            "pid": 123 if ready else None,
            "url": "http://127.0.0.1:18200" if ready else None,
            "active_config": self.active_config if ready else None,
            "api_key_configured": False,
            "exit_code": None,
        }

    def _promote(self) -> None:
        if self.running is None and self.pending:
            self.running = self.pending.pop(0)

    def _finish_running(self) -> None:
        prompt_id = self.running
        if prompt_id is None:
            return
        index = self.index_by_id[prompt_id]
        success = self.fail_index != index
        self.completed[prompt_id] = {
            "status": {
                "completed": True,
                "status_str": "success" if success else "error",
            },
            "outputs": {}
            if not success
            else {
                "1": {
                    "images": [
                        {
                            "filename": f"{prompt_id}.png",
                            "subfolder": "",
                            "type": "output",
                            "metadata": {"width": 512, "height": 512},
                        }
                    ]
                }
            },
        }
        self.events.append("history-finish")
        self.running = None
        self._promote()

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method
        if path == "/api/launcher/info":
            return httpx.Response(
                200,
                json={"token": self.token, "draft": self.active_config, "status": self.status()},
            )
        if path == "/api/launcher/status":
            return httpx.Response(200, json=self.status())
        if path == "/api/launcher/stop" and method == "POST":
            assert request.headers.get("X-KVMem-Token") == self.token
            self.stop_calls += 1
            self.events.append("stop")
            self.state = "stopped"
            return httpx.Response(200, json=self.status())
        if path == "/api/launcher/start" and method == "POST":
            assert request.headers.get("X-KVMem-Token") == self.token
            self.start_calls += 1
            self.active_config = json.loads(request.content.decode("utf-8"))
            self.state = "ready"
            self.events.append("start")
            return httpx.Response(200, json=self.status())
        if path == "/queue":
            return httpx.Response(
                200,
                json={
                    "queue_running": [["0", self.running]] if self.running else [],
                    "queue_pending": [["0", prompt_id] for prompt_id in self.pending],
                },
            )
        if path == "/system_stats":
            loaded = self.comfy_loaded or bool(self.running) or bool(self.pending)
            return httpx.Response(
                200,
                json={"devices": [{"torch_vram_total": _LOADED_VRAM if loaded else _IDLE_VRAM}]},
            )
        if path == "/free" and method == "POST":
            payload = json.loads(request.content.decode("utf-8"))
            assert payload["unload_models"] is True
            self.free_calls += 1
            self.events.append("free")
            self.comfy_loaded = False
            return httpx.Response(200)
        if path == "/prompt" and method == "POST":
            payload = json.loads(request.content.decode("utf-8"))
            self.workflows.append(payload["prompt"])
            prompt_id = f"p{len(self.prompt_ids)}"
            self.prompt_ids.append(prompt_id)
            self.index_by_id[prompt_id] = len(self.prompt_ids) - 1
            self.pending.append(prompt_id)
            self.comfy_loaded = True
            self.events.append("prompt")
            self._promote()
            return httpx.Response(200, json={"prompt_id": prompt_id, "node_errors": {}})
        if path.startswith("/history/"):
            prompt_id = path.split("/history/", 1)[1]
            if prompt_id in self.completed:
                return httpx.Response(200, json={prompt_id: self.completed[prompt_id]})
            if prompt_id == self.running:
                self._finish_running()
                return httpx.Response(200, json={prompt_id: self.completed[prompt_id]})
            return httpx.Response(200, json={})
        if path.startswith("/api/jobs/") and path.endswith("/cancel") and method == "POST":
            prompt_id = path[len("/api/jobs/") : -len("/cancel")]
            self.cancel_calls.append(prompt_id)
            if prompt_id == self.running:
                self.events.append("cancel-running")
                self.running = None
                self._promote()
                return httpx.Response(200, json={"cancelled": True})
            if prompt_id in self.pending:
                self.pending.remove(prompt_id)
                self.events.append("cancel-pending")
                return httpx.Response(200, json={"cancelled": True})
            return httpx.Response(200, json={"cancelled": False})
        if path == "/view":
            return httpx.Response(200, content=b"fake-image")
        return httpx.Response(404, json={"error": f"unexpected {method} {path}"})


def _coordinator(fake: FakeBatchLocalServices) -> LocalGPUCoordinator:
    return LocalGPUCoordinator(
        transport=httpx.MockTransport(fake.handler),
        poll_interval=0.01,
    )


def _workflow(index: int) -> dict[str, Any]:
    return {str(index): {"class_type": "SaveImage", "inputs": {"index": index}}}


async def test_gpu_batch_submits_native_queue_once_and_restarts_llm_once(
    tmp_path: Path,
) -> None:
    fake = FakeBatchLocalServices()
    coordinator = _coordinator(fake)
    progress: list[str] = []

    async def report(message: str) -> None:
        progress.append(message)

    workflows = [_workflow(index) for index in range(3)]
    result = await coordinator.run_jobs(
        workflows=workflows,
        config_id="fake-config",
        label="Fake Batch",
        workspace=tmp_path,
        timeout_s=5.0,
        progress=report,
    )

    assert progress == [
        "等待 LLM 结束",
        "正在停止 LLM",
        "正在生成 3 张图片",
        "正在释放 ComfyUI",
        "正在恢复 LLM",
        "生成完成",
    ]
    assert fake.stop_calls == 1
    assert fake.start_calls == 1
    assert fake.prompt_ids == ["p0", "p1", "p2"]
    assert fake.workflows == workflows
    assert fake.events.count("prompt") == 3
    prompt_positions = [i for i, event in enumerate(fake.events) if event == "prompt"]
    history_positions = [i for i, event in enumerate(fake.events) if event == "history-finish"]
    assert max(prompt_positions) < min(history_positions)
    assert fake.events.index("start") > max(history_positions)
    assert fake.free_calls == 2
    assert fake.cancel_calls == []
    assert fake.state == "ready"
    assert fake.running is None and fake.pending == []
    assert fake.comfy_loaded is False
    assert result["requested_count"] == 3
    assert result["completed_count"] == 3
    assert [job["index"] for job in result["jobs"]] == [0, 1, 2]
    assert [job["prompt_id"] for job in result["jobs"]] == ["p0", "p1", "p2"]
    assert result["errors"] == []
    assert result["cancelled_indices"] == []
    for index, job in enumerate(result["jobs"]):
        image = job["images"][0]
        assert image["path"].startswith("outputs/comfyui/")
        assert (tmp_path / image["path"]).read_bytes() == b"fake-image"
        assert job["prompt_id"] == f"p{index}"


async def test_gpu_batch_failure_cancels_rest_and_still_restores_llm_once(
    tmp_path: Path,
) -> None:
    fake = FakeBatchLocalServices(fail_index=1)
    coordinator = _coordinator(fake)
    progress: list[str] = []

    async def report(message: str) -> None:
        progress.append(message)

    result = await coordinator.run_jobs(
        workflows=[_workflow(index) for index in range(4)],
        config_id="fake-config",
        workspace=tmp_path,
        timeout_s=5.0,
        progress=report,
    )

    assert fake.stop_calls == 1
    assert fake.start_calls == 1
    assert fake.free_calls == 2
    assert fake.state == "ready"
    assert fake.running is None and fake.pending == []
    assert fake.comfy_loaded is False
    assert result["requested_count"] == 4
    assert result["completed_count"] == 1
    assert [job["index"] for job in result["jobs"]] == [0]
    assert result["errors"][0]["index"] == 1
    assert "ComfyUI 生成失败" in result["errors"][0]["error"]
    assert result["cancelled_indices"] == [2, 3]
    assert "p2" in fake.cancel_calls and "p3" in fake.cancel_calls
    assert fake.events.count("cancel-running") >= 2
    assert progress.index("正在生成 4 张图片") < progress.index("正在释放 ComfyUI")
    assert progress[-1] == "生成完成"


async def test_gpu_batch_submission_failure_cancels_submitted_queue(
    tmp_path: Path,
) -> None:
    class RejectingFake(FakeBatchLocalServices):
        def handler(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == "/prompt" and len(self.prompt_ids) == 1:
                return httpx.Response(
                    200,
                    json={"node_errors": {"1": "invalid workflow"}, "prompt_id": ""},
                )
            return super().handler(request)

    fake = RejectingFake()
    coordinator = _coordinator(fake)
    with pytest.raises(GPUCoordinationError, match=r"提交第 2/3 张工作流失败"):
        await coordinator.run_jobs(
            workflows=[_workflow(index) for index in range(3)],
            config_id="fake-config",
            workspace=tmp_path,
            timeout_s=5.0,
        )

    assert fake.stop_calls == 1
    assert fake.start_calls == 1
    assert fake.state == "ready"
    assert fake.running is None and fake.pending == []
    assert fake.comfy_loaded is False
    assert "p0" in fake.cancel_calls


def test_plugin_worker_timeout_scales_for_gpu_batch() -> None:
    gpu_record = SimpleNamespace(
        manifest=SimpleNamespace(permissions=[SimpleNamespace(id="gpu.comfyui")])
    )
    other_record = SimpleNamespace(manifest=SimpleNamespace(permissions=[]))
    assert (
        _plugin_tool_timeout(
            gpu_record,
            {"jobs": [{} for _ in range(3)], "timeout_s": 600},
        )
        == 3 * 600 + 3 * 120 + 300
    )
    assert _plugin_tool_timeout(
        gpu_record, {"prompt": "legacy single image", "timeout_s": 60}
    ) == 480
    assert _plugin_tool_timeout(other_record, {"path": "x"}) == 120
    assert _plugin_tool_timeout(other_record, {"path": "x", "timeout_s": 180}) == 240
    shell_record = SimpleNamespace(
        manifest=SimpleNamespace(permissions=[SimpleNamespace(id="shell.exec")])
    )
    assert _plugin_tool_timeout(shell_record, {"path": "x"}) == 360
    assert (
        _plugin_tool_timeout(
            gpu_record,
            {"workflows": [{}, {}, {}], "timeout_s": 60},
        )
        == 3 * 60 + 3 * 120 + 300
    )


async def test_cancel_during_llm_stop_still_restores_llm_once(tmp_path: Path) -> None:
    class HangingStopFake(FakeBatchLocalServices):
        def handler(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/launcher/stop" and request.method == "POST":
                self.stop_calls += 1
                self.events.append("stop")
                self.state = "stopping"
                return httpx.Response(200, json=self.status())
            return super().handler(request)

    fake = HangingStopFake()
    coordinator = _coordinator(fake)
    task = asyncio.create_task(
        coordinator.run_jobs(
            workflows=[_workflow(0)],
            config_id="fake-config",
            workspace=tmp_path,
            timeout_s=5.0,
        )
    )
    for _ in range(100):
        if fake.stop_calls:
            break
        await asyncio.sleep(0.01)
    assert fake.stop_calls == 1 and fake.state == "stopping"
    task.cancel()
    # The cancelled stop wait is followed by the same cleanup/restore path.
    fake.state = "stopped"
    with pytest.raises(asyncio.CancelledError):
        await task

    assert fake.prompt_ids == []
    assert fake.start_calls == 1
    assert fake.state == "ready"
    assert fake.comfy_loaded is False
    assert coordinator._llm_restart_config is None
