from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from ccwerner.core.gpu_coordinator import GPUCoordinationError, LocalGPUCoordinator

_IDLE_VRAM = 64 * 1024 * 1024
_LOADED_VRAM = 6 * 1024 * 1024 * 1024
_IMAGE_BYTES = b"\x89PNG\r\n\x1a\nfake-image"


class FakeLocalServices:
    def __init__(self) -> None:
        self.token = "fake-token"
        self.state = "ready"
        self.active_config: dict[str, Any] | None = {
            "schema_version": 1,
            "parameters": {"Backend": "polystrata", "Port": 18200, "Model": "fake.gguf"},
        }
        self.comfy_loaded = True
        self.external_comfy_busy = False
        self.history_polls_remaining = 1
        self.fail_history = False
        self.events: list[str] = []
        self.stop_calls = 0
        self.start_calls = 0
        self.start_payloads: list[dict[str, Any]] = []
        self.prompt_workflows: list[dict[str, Any]] = []
        self.current_prompt: dict[str, Any] | None = None
        self.current_prompt_polls = 0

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

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        path = url.path
        method = request.method
        if path == "/api/launcher/info":
            return httpx.Response(
                200,
                json={
                    "token": self.token,
                    "draft": self.active_config,
                    "status": self.status(),
                },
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
            payload = json.loads(request.content.decode("utf-8"))
            self.start_payloads.append(payload)
            self.active_config = payload
            self.state = "ready"
            self.events.append("start")
            return httpx.Response(200, json=self.status())
        if path == "/queue":
            busy = self.external_comfy_busy or self.current_prompt is not None
            return httpx.Response(
                200,
                json={
                    "queue_running": ["job"] if busy else [],
                    "queue_pending": [],
                },
            )
        if path == "/system_stats":
            return httpx.Response(
                200,
                json={
                    "devices": [
                        {
                            "torch_vram_total": (
                                _LOADED_VRAM if self.comfy_loaded else _IDLE_VRAM
                            )
                        }
                    ]
                },
            )
        if path == "/free" and method == "POST":
            payload = json.loads(request.content.decode("utf-8"))
            assert payload["unload_models"] is True
            assert payload["free_memory"] is True
            self.events.append("free")
            self.comfy_loaded = False
            return httpx.Response(200)
        if path == "/prompt" and method == "POST":
            payload = json.loads(request.content.decode("utf-8"))
            workflow = payload["prompt"]
            self.prompt_workflows.append(workflow)
            self.events.append("prompt")
            self.current_prompt = workflow
            self.current_prompt_polls = 0
            self.comfy_loaded = True
            return httpx.Response(
                200,
                json={"prompt_id": "fake-prompt", "number": 1, "node_errors": {}},
            )
        if path == "/history/fake-prompt":
            if self.current_prompt is None:
                return httpx.Response(200, json={})
            if self.current_prompt_polls < self.history_polls_remaining:
                self.current_prompt_polls += 1
                return httpx.Response(200, json={})
            status_str = "error" if self.fail_history else "success"
            item = {
                "status": {"completed": True, "status_str": status_str},
                "outputs": {} if self.fail_history else {
                    "1": {
                        "images": [
                            {
                                "filename": "fake image.png",
                                "subfolder": "",
                                "type": "output",
                                "metadata": {"width": 512, "height": 768},
                            }
                        ]
                    }
                },
            }
            self.current_prompt = None
            return httpx.Response(200, json={"fake-prompt": item})
        if path == "/view":
            assert url.params.get("filename") == "fake image.png"
            assert url.params.get("type") == "output"
            return httpx.Response(200, content=_IMAGE_BYTES)
        return httpx.Response(404, json={"error": f"unexpected {method} {path}"})


def _coordinator(fake: FakeLocalServices) -> LocalGPUCoordinator:
    return LocalGPUCoordinator(
        transport=httpx.MockTransport(fake.handler),
        poll_interval=0.01,
    )


async def test_gpu_job_switches_llm_comfyui_and_restores_llm(tmp_path: Path) -> None:
    fake = FakeLocalServices()
    coordinator = _coordinator(fake)
    progress: list[str] = []

    async def report(message: str) -> None:
        progress.append(message)

    workflow = {"1": {"class_type": "SaveImage", "inputs": {"images": ["2", 0]}}}
    result = await coordinator.run_job(
        workflow=workflow,
        config_id="fake-config",
        label="Fake Config",
        workspace=tmp_path,
        timeout_s=5.0,
        progress=report,
    )

    assert progress == [
        "等待 LLM 结束",
        "正在停止 LLM",
        "正在生成图片",
        "正在释放 ComfyUI",
        "正在恢复 LLM",
        "生成完成",
    ]
    assert fake.events == ["stop", "free", "prompt", "free", "start"]
    assert fake.stop_calls == 1
    assert fake.start_calls == 1
    assert fake.start_payloads[0]["parameters"]["Port"] == 18200
    assert fake.prompt_workflows == [workflow]
    assert fake.state == "ready"
    assert fake.comfy_loaded is False
    assert fake.current_prompt is None
    assert result["config_id"] == "fake-config"
    assert result["prompt_id"] == "fake-prompt"
    assert len(result["images"]) == 1
    image = result["images"][0]
    assert image["path"].startswith("outputs/comfyui/")
    assert image["width"] == 512
    assert image["height"] == 768
    assert (tmp_path / image["path"]).read_bytes() == _IMAGE_BYTES


async def test_llm_lease_waits_for_active_llm_call_before_comfy_switch(
    tmp_path: Path,
) -> None:
    fake = FakeLocalServices()
    coordinator = _coordinator(fake)
    lease_entered = asyncio.Event()
    release_lease = asyncio.Event()
    progress: list[str] = []

    async def hold_llm_call() -> None:
        async with coordinator.llm_lease():
            lease_entered.set()
            await release_lease.wait()

    async def report(message: str) -> None:
        progress.append(message)

    holder = asyncio.create_task(hold_llm_call())
    await asyncio.wait_for(lease_entered.wait(), timeout=2)
    job = asyncio.create_task(
        coordinator.run_job(
            workflow={"1": {"class_type": "SaveImage", "inputs": {}}},
            config_id="fake-config",
            workspace=tmp_path,
            timeout_s=5.0,
            progress=report,
        )
    )
    for _ in range(100):
        if "等待 LLM 结束" in progress:
            break
        await asyncio.sleep(0.01)
    assert "等待 LLM 结束" in progress
    await asyncio.sleep(0.05)
    assert not job.done()
    assert fake.stop_calls == 0
    assert fake.events.count("free") == 1  # initial cleanup in llm_lease only

    release_lease.set()
    await asyncio.wait_for(holder, timeout=2)
    result = await asyncio.wait_for(job, timeout=2)
    assert result["images"]
    assert "正在停止 LLM" in progress
    assert fake.stop_calls == 1
    assert fake.state == "ready"


async def test_llm_lease_unloads_idle_comfyui_before_local_llm_call() -> None:
    fake = FakeLocalServices()
    fake.comfy_loaded = True
    coordinator = _coordinator(fake)

    async with coordinator.llm_lease():
        assert fake.comfy_loaded is False
        assert fake.stop_calls == 0

    assert "free" in fake.events
    assert fake.events.count("stop") == 0


async def test_llm_lease_does_not_free_a_busy_comfyui() -> None:
    fake = FakeLocalServices()
    fake.comfy_loaded = True
    fake.external_comfy_busy = True
    coordinator = _coordinator(fake)

    with pytest.raises(GPUCoordinationError, match="ComfyUI 正在处理其他任务"):
        async with coordinator.llm_lease():
            raise AssertionError("lease must not be acquired while ComfyUI is busy")

    assert "free" not in fake.events
    assert fake.comfy_loaded is True
    assert fake.stop_calls == 0


async def test_gpu_job_does_not_stop_llm_when_comfyui_queue_is_busy(
    tmp_path: Path,
) -> None:
    fake = FakeLocalServices()
    fake.external_comfy_busy = True
    coordinator = _coordinator(fake)

    with pytest.raises(GPUCoordinationError, match="ComfyUI 正在处理其他任务"):
        await coordinator.run_job(
            workflow={"1": {"class_type": "SaveImage", "inputs": {}}},
            config_id="fake-config",
            workspace=tmp_path,
        )

    assert fake.state == "ready"
    assert fake.stop_calls == 0
    assert "stop" not in fake.events


async def test_gpu_job_restores_llm_after_comfyui_generation_error(
    tmp_path: Path,
) -> None:
    fake = FakeLocalServices()
    fake.fail_history = True
    coordinator = _coordinator(fake)

    with pytest.raises(GPUCoordinationError, match="ComfyUI 生成失败"):
        await coordinator.run_job(
            workflow={"1": {"class_type": "SaveImage", "inputs": {}}},
            config_id="fake-config",
            workspace=tmp_path,
            timeout_s=5.0,
        )

    assert fake.state == "ready"
    assert fake.comfy_loaded is False
    assert fake.start_calls == 1
    assert fake.events[-1] == "start"
