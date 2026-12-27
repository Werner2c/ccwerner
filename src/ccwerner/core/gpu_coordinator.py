from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

log = logging.getLogger(__name__)

DEFAULT_KVMEM_CONSOLE_URL = "http://127.0.0.1:18199"
DEFAULT_COMFYUI_URL = "http://127.0.0.1:8188"

_COMFY_IDLE_MAX_BYTES = 512 * 1024 * 1024
_COMFY_RELEASE_TOLERANCE_BYTES = 256 * 1024 * 1024
_KV_STOP_TIMEOUT = 30.0
_LLM_START_TIMEOUT = 240.0
_COMFY_RELEASE_TIMEOUT = 30.0

ProgressFn = Callable[[str], Awaitable[None]]


class GPUCoordinationError(RuntimeError):
    """The local GPU workload could not be switched safely."""


class GPUUnavailableError(GPUCoordinationError):
    """A local service is not reachable."""


class LocalGPUCoordinator:
    """Serialize local LLM calls and ComfyUI jobs across one sidecar process.

    ``llm_lease`` wraps every LLM model call. A ComfyUI job holds the same
    asyncio lock for the full switch: wait for LLM calls, stop KVMem, run the
    ComfyUI workflow, unload ComfyUI, restart KVMem, then release the lock.
    """

    def __init__(
        self,
        *,
        kvmem_console_url: str = DEFAULT_KVMEM_CONSOLE_URL,
        comfyui_url: str = DEFAULT_COMFYUI_URL,
        transport: httpx.AsyncBaseTransport | None = None,
        poll_interval: float = 0.5,
    ):
        self.kvmem_console_url = kvmem_console_url.rstrip("/")
        self.comfyui_url = comfyui_url.rstrip("/")
        self._transport = transport
        self._poll_interval = poll_interval
        self._lock = asyncio.Lock()
        self._comfy_may_be_loaded = True
        self._comfy_baseline_vram: int | None = None
        self._llm_restart_config: dict[str, Any] | None = None

    # ---- HTTP helpers -----------------------------------------------------

    def _client(self, timeout: float) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=self._transport,
            trust_env=False,
            timeout=httpx.Timeout(timeout),
        )

    async def _request_json(
        self,
        method: str,
        url: str,
        *,
        payload: Any | None = None,
        headers: dict[str, str] | None = None,
        timeout: float = 15.0,
    ) -> Any:
        try:
            async with self._client(timeout) as client:
                response = await client.request(method, url, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise GPUUnavailableError(f"无法连接本地服务 {url}: {exc}") from exc
        if response.status_code >= 400:
            try:
                detail = response.json().get("error") or response.text
            except ValueError:
                detail = response.text
            raise GPUCoordinationError(
                f"本地服务返回错误 HTTP {response.status_code} ({url}): "
                f"{str(detail)[:500]}"
            )
        if not response.content.strip():
            # ComfyUI /free returns an empty 200 response.
            return {}
        try:
            return response.json()
        except ValueError as exc:
            raise GPUCoordinationError(f"本地服务返回了无效的 JSON：{url}") from exc

    async def _request_bytes(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        timeout: float = 60.0,
    ) -> bytes:
        try:
            async with self._client(timeout) as client:
                response = await client.get(url, params=params)
        except httpx.HTTPError as exc:
            raise GPUUnavailableError(f"无法下载 ComfyUI 输出文件: {exc}") from exc
        if response.status_code >= 400:
            raise GPUCoordinationError(
                f"下载 ComfyUI 输出文件失败 HTTP {response.status_code}: "
                f"{response.text[:300]}"
            )
        return response.content

    # ---- KVMem control ----------------------------------------------------

    async def _kvmem_info(self) -> dict[str, Any]:
        result = await self._request_json(
            "GET", f"{self.kvmem_console_url}/api/launcher/info"
        )
        if not isinstance(result, dict):
            raise GPUCoordinationError("KVMem 控制器返回了意外的状态")
        return result

    async def _kvmem_status(self) -> dict[str, Any]:
        result = await self._request_json(
            "GET", f"{self.kvmem_console_url}/api/launcher/status"
        )
        if not isinstance(result, dict):
            raise GPUCoordinationError("KVMem 控制器返回了意外的状态")
        return result

    async def _kvmem_action(
        self,
        path: str,
        token: str,
        payload: dict[str, Any] | None = None,
    ) -> Any:
        return await self._request_json(
            "POST",
            f"{self.kvmem_console_url}{path}",
            payload=payload or {},
            headers={"X-KVMem-Token": token},
            timeout=30.0,
        )

    async def _wait_for_kvmem_state(
        self,
        accepted: tuple[str, ...],
        *,
        timeout: float,
        description: str,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        last: dict[str, Any] = {}
        while True:
            last = await self._kvmem_status()
            state = str(last.get("state") or "")
            if state in accepted:
                return last
            if state == "exited" and last.get("exit_code") not in (None, 0):
                raise GPUCoordinationError(
                    f"KVMem 推理服务异常退出（exit code {last.get('exit_code')}）"
                )
            if time.monotonic() > deadline:
                raise GPUCoordinationError(
                    f"等待 KVMem {description}超时（state={state or 'unknown'}）"
                )
            await asyncio.sleep(self._poll_interval)

    async def _ensure_llm_ready(self, info: dict[str, Any] | None = None) -> None:
        if info is None:
            info = await self._kvmem_info()
        status = info.get("status") or {}
        state = str(status.get("state") or "")
        if state == "ready":
            return
        if state == "starting":
            await self._wait_for_kvmem_state(
                ("ready",), timeout=_LLM_START_TIMEOUT, description="启动"
            )
            return
        if state not in ("stopped", "exited"):
            raise GPUCoordinationError(
                f"KVMem 当前状态为 {state or 'unknown'}，无法恢复本地 LLM"
            )
        config = self._llm_restart_config or info.get("draft")
        if not isinstance(config, dict) or not isinstance(config.get("parameters"), dict):
            raise GPUCoordinationError(
                "本地 LLM 未运行，且找不到可用于启动的配置；请先在 KVMem 中启动服务"
            )
        token = str(info.get("token") or "")
        if not token:
            raise GPUCoordinationError("KVMem 控制器没有返回控制 token")
        await self._kvmem_action("/api/launcher/start", token, config)
        await self._wait_for_kvmem_state(
            ("ready",), timeout=_LLM_START_TIMEOUT, description="启动"
        )

    async def _stop_llm_for_comfy(self) -> dict[str, Any]:
        info = await self._kvmem_info()
        status = info.get("status") or {}
        state = str(status.get("state") or "")
        if state == "starting":
            await self._wait_for_kvmem_state(
                ("ready",), timeout=_LLM_START_TIMEOUT, description="启动"
            )
            info = await self._kvmem_info()
            status = info.get("status") or {}
            state = str(status.get("state") or "")
        if state != "ready":
            raise GPUCoordinationError(
                f"本地 LLM 当前不是可用状态（state={state or 'unknown'}），"
                "无法确认显存可以安全切换；已取消 ComfyUI 任务"
            )
        if status.get("api_key_configured"):
            raise GPUCoordinationError(
                "KVMem 配置了 API Key；当前桥接器无法在停止后安全恢复该密钥，"
                "因此没有停止 LLM，也没有提交 ComfyUI 任务"
            )
        config = status.get("active_config")
        if not isinstance(config, dict) or not isinstance(config.get("parameters"), dict):
            raise GPUCoordinationError(
                "KVMem 没有返回可保存的当前启动配置，无法在生图后恢复 LLM；已取消任务"
            )
        token = str(info.get("token") or "")
        if not token:
            raise GPUCoordinationError("KVMem 控制器没有返回控制 token")
        self._llm_restart_config = config
        await self._kvmem_action("/api/launcher/stop", token, {})
        await self._wait_for_kvmem_state(
            ("stopped", "exited"), timeout=_KV_STOP_TIMEOUT, description="停止"
        )
        return config

    async def _restart_llm(self, config: dict[str, Any]) -> None:
        info = await self._kvmem_info()
        status = info.get("status") or {}
        state = str(status.get("state") or "")
        if state == "ready":
            return
        if state == "starting":
            await self._wait_for_kvmem_state(
                ("ready",), timeout=_LLM_START_TIMEOUT, description="启动"
            )
            return
        if state == "stopping":
            # A cancelled stop wait can leave the service mid-transition.
            await self._wait_for_kvmem_state(
                ("stopped", "exited"), timeout=_KV_STOP_TIMEOUT, description="停止"
            )
            info = await self._kvmem_info()
            status = info.get("status") or {}
            state = str(status.get("state") or "")
            if state == "ready":
                return
        token = str(info.get("token") or "")
        if not token:
            raise GPUCoordinationError("KVMem 控制器没有返回控制 token")
        await self._kvmem_action("/api/launcher/start", token, config)
        await self._wait_for_kvmem_state(
            ("ready",), timeout=_LLM_START_TIMEOUT, description="启动"
        )

    # ---- ComfyUI ----------------------------------------------------------

    async def _comfy_queue(self) -> dict[str, Any]:
        result = await self._request_json("GET", f"{self.comfyui_url}/queue")
        if not isinstance(result, dict):
            raise GPUCoordinationError("ComfyUI 返回了意外的队列状态")
        return result

    @staticmethod
    def _queue_busy(queue: dict[str, Any]) -> bool:
        return bool(queue.get("queue_running") or queue.get("queue_pending"))

    async def _assert_comfy_idle(self) -> None:
        queue = await self._comfy_queue()
        if self._queue_busy(queue):
            raise GPUCoordinationError(
                "ComfyUI 正在处理其他任务，请等待其结束后再试"
            )

    @staticmethod
    def _queue_prompt_ids(queue: dict[str, Any]) -> set[str]:
        prompt_ids: set[str] = set()
        for key in ("queue_running", "queue_pending"):
            items = queue.get(key)
            if not isinstance(items, list):
                continue
            for item in items:
                if isinstance(item, (list, tuple)) and len(item) >= 2:
                    prompt_ids.add(str(item[1]))
        return prompt_ids

    async def _cancel_comfy_prompts(self, prompt_ids: list[str]) -> None:
        """Cancel specific jobs in ComfyUI's native queue (running and pending)."""
        ids = list(dict.fromkeys(prompt_id for prompt_id in prompt_ids if prompt_id))
        if not ids:
            return
        for prompt_id in ids:
            await self._request_json(
                "POST",
                f"{self.comfyui_url}/api/jobs/{quote(prompt_id, safe='')}/cancel",
                timeout=20.0,
            )
        deadline = time.monotonic() + 30.0
        while True:
            queue = await self._comfy_queue()
            if not (self._queue_prompt_ids(queue) & set(ids)):
                return
            if time.monotonic() > deadline:
                raise GPUCoordinationError("取消 ComfyUI 队列任务超时")
            await asyncio.sleep(self._poll_interval)

    async def _comfy_stats(self) -> dict[str, Any]:
        result = await self._request_json("GET", f"{self.comfyui_url}/system_stats")
        if not isinstance(result, dict):
            raise GPUCoordinationError("ComfyUI 返回了意外的系统状态")
        return result

    @staticmethod
    def _torch_vram_total(stats: dict[str, Any]) -> int:
        devices = stats.get("devices")
        if not isinstance(devices, list):
            return 0
        totals = [
            int(device.get("torch_vram_total") or 0)
            for device in devices
            if isinstance(device, dict)
        ]
        return max(totals, default=0)

    async def _free_comfy_and_wait(
        self,
        *,
        upper_bound: int | None = None,
        timeout: float = _COMFY_RELEASE_TIMEOUT,
    ) -> int:
        # Never unload models out from under an actively running job.
        await self._assert_comfy_idle()
        await self._request_json(
            "POST",
            f"{self.comfyui_url}/free",
            payload={"unload_models": True, "free_memory": True},
        )
        limit = upper_bound if upper_bound is not None else _COMFY_IDLE_MAX_BYTES
        deadline = time.monotonic() + timeout
        last_total: int | None = None
        while True:
            queue = await self._comfy_queue()
            if self._queue_busy(queue):
                raise GPUCoordinationError(
                    "ComfyUI 队列在执行其他任务，无法确认模型已卸载"
                )
            stats = await self._comfy_stats()
            last_total = self._torch_vram_total(stats)
            if last_total <= limit:
                return last_total
            if time.monotonic() > deadline:
                raise GPUCoordinationError(
                    "ComfyUI 没有释放显存"
                    f"（当前 torch_vram_total={last_total}, 目标不超过 {limit} bytes）"
                )
            await asyncio.sleep(self._poll_interval)

    async def _submit_comfy(self, workflow: dict[str, Any]) -> str:
        result = await self._request_json(
            "POST",
            f"{self.comfyui_url}/prompt",
            payload={
                "prompt": workflow,
                "client_id": f"ccwerner-{uuid.uuid4().hex}",
            },
            timeout=30.0,
        )
        if not isinstance(result, dict):
            raise GPUCoordinationError("ComfyUI 没有返回任务 id")
        node_errors = result.get("node_errors")
        if node_errors:
            raise GPUCoordinationError(
                "ComfyUI 拒绝了工作流：" + str(node_errors)[:800]
            )
        prompt_id = str(result.get("prompt_id") or "")
        if not prompt_id:
            raise GPUCoordinationError("ComfyUI 没有返回任务 id")
        return prompt_id

    async def _wait_for_comfy_history(
        self,
        prompt_id: str,
        *,
        timeout_s: float,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout_s
        while True:
            result = await self._request_json(
                "GET",
                f"{self.comfyui_url}/history/{quote(prompt_id, safe='')}",
            )
            item = result.get(prompt_id) if isinstance(result, dict) else None
            if isinstance(item, dict):
                status = item.get("status") or {}
                status_str = str(status.get("status_str") or "")
                if status.get("completed") and status_str == "success":
                    return item
                if status_str == "error" or (
                    status.get("completed") and status_str != "success"
                ):
                    raise GPUCoordinationError(
                        f"ComfyUI 生成失败（status={status_str or 'unknown'}）"
                    )
            if time.monotonic() > deadline:
                raise GPUCoordinationError(
                    f"ComfyUI 生图超时（prompt_id={prompt_id}，{timeout_s:g}s）"
                )
            await asyncio.sleep(max(0.1, min(1.0, self._poll_interval)))

    async def _download_images(
        self,
        history: dict[str, Any],
        *,
        workspace: Path,
        prompt_id: str,
    ) -> list[dict[str, Any]]:
        outputs = history.get("outputs")
        if not isinstance(outputs, dict):
            raise GPUCoordinationError("ComfyUI 没有返回输出信息")
        output_dir = workspace / "outputs" / "comfyui"
        output_dir.mkdir(parents=True, exist_ok=True)
        downloaded: list[dict[str, Any]] = []
        for node_output in outputs.values():
            if not isinstance(node_output, dict):
                continue
            images = node_output.get("images")
            if not isinstance(images, list):
                continue
            for image in images:
                if not isinstance(image, dict):
                    continue
                filename = str(image.get("filename") or "")
                if not filename:
                    continue
                subfolder = str(image.get("subfolder") or "")
                image_type = str(image.get("type") or "output")
                content = await self._request_bytes(
                    f"{self.comfyui_url}/view",
                    params={
                        "filename": filename,
                        "subfolder": subfolder,
                        "type": image_type,
                    },
                )
                safe_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", Path(filename).name)
                safe_name = safe_name.strip(". ") or "image.png"
                target = output_dir / (
                    f"{int(time.time())}_{uuid.uuid4().hex[:6]}_{safe_name[:120]}"
                )
                target.write_bytes(content)
                metadata = image.get("metadata")
                record: dict[str, Any] = {
                    "path": target.relative_to(workspace).as_posix(),
                    "filename": filename,
                }
                if isinstance(metadata, dict):
                    if isinstance(metadata.get("width"), int):
                        record["width"] = metadata["width"]
                    if isinstance(metadata.get("height"), int):
                        record["height"] = metadata["height"]
                downloaded.append(record)
        if not downloaded:
            raise GPUCoordinationError(
                f"ComfyUI 任务完成但没有返回图片（prompt_id={prompt_id}）"
            )
        return downloaded

    # ---- Public API -------------------------------------------------------

    @asynccontextmanager
    async def llm_lease(self) -> AsyncIterator[None]:
        """Hold the GPU lease for one local LLM model call."""
        async with self._lock:
            try:
                info = await self._kvmem_info()
            except GPUUnavailableError as exc:
                # A user without the local KVMem stack should not lose normal
                # cloud-provider chats just because the bridge plugin is enabled.
                log.debug("KVMem console unavailable; skipping LLM GPU lease: %s", exc)
                yield
                return
            if self._comfy_may_be_loaded:
                try:
                    self._comfy_baseline_vram = await self._free_comfy_and_wait()
                    self._comfy_may_be_loaded = False
                except GPUUnavailableError:
                    # No ComfyUI process listening means it cannot hold VRAM.
                    self._comfy_may_be_loaded = False
            await self._ensure_llm_ready(info)
            yield

    async def run_job(
        self,
        *,
        workflow: dict[str, Any],
        config_id: str,
        workspace: Path,
        label: str = "",
        timeout_s: float = 600.0,
        progress: ProgressFn | None = None,
    ) -> dict[str, Any]:
        """Stop the LLM, run one ComfyUI workflow, then restore the LLM."""
        if not isinstance(workflow, dict) or not workflow:
            raise GPUCoordinationError("ComfyUI workflow 必须是非空 JSON 对象")
        try:
            timeout_s = max(1.0, min(float(timeout_s), 3600.0))
        except (TypeError, ValueError):
            timeout_s = 600.0
        workspace = Path(workspace).resolve()
        started = time.monotonic()
        await self._notify(progress, "等待 LLM 结束")
        async with self._lock:
            # Check ComfyUI before touching KVMem: if somebody else is using the
            # GPU, do not turn an already-busy state into a new LLM/Comfy overlap.
            await self._assert_comfy_idle()
            baseline: int | None = None
            result: dict[str, Any] = {}
            outcome_error: BaseException | None = None
            restart_config: dict[str, Any] | None = None
            try:
                await self._notify(progress, "正在停止 LLM")
                restart_config = await self._stop_llm_for_comfy()
                await self._notify(progress, "正在生成图片")
                baseline = await self._free_comfy_and_wait()
                self._comfy_baseline_vram = baseline
                self._comfy_may_be_loaded = True
                prompt_id = await self._submit_comfy(workflow)
                history = await self._wait_for_comfy_history(
                    prompt_id, timeout_s=timeout_s
                )
                images = await self._download_images(
                    history, workspace=workspace, prompt_id=prompt_id
                )
                result = {
                    "config_id": config_id,
                    "label": label or config_id,
                    "prompt_id": prompt_id,
                    "images": images,
                    "elapsed_s": round(time.monotonic() - started, 1),
                }
            except BaseException as exc:  # noqa: BLE001 - cleanup must run for cancellation too
                outcome_error = exc

            # If cancellation or an exception landed while stopping the LLM,
            # _stop_llm_for_comfy may not have returned its config to us yet.
            if restart_config is None:
                restart_config = self._llm_restart_config
            cleanup_error: BaseException | None = None
            if restart_config is not None:
                try:
                    await self._notify(progress, "正在释放 ComfyUI")
                    upper = (
                        baseline + _COMFY_RELEASE_TOLERANCE_BYTES
                        if baseline is not None
                        else self._comfy_baseline_vram
                    )
                    self._comfy_baseline_vram = await self._free_comfy_and_wait(
                        upper_bound=upper
                    )
                    self._comfy_may_be_loaded = False
                except BaseException as exc:  # noqa: BLE001 - keep LLM unloaded on failure
                    cleanup_error = exc
                    self._comfy_may_be_loaded = True

                if cleanup_error is None:
                    try:
                        await self._notify(progress, "正在恢复 LLM")
                        await self._restart_llm(restart_config)
                        self._llm_restart_config = None
                        await self._notify(progress, "生成完成")
                        # Give the renderer a moment to paint the terminal status
                        # before the tool result starts the next LLM model call.
                        await asyncio.sleep(0.25)
                    except BaseException as exc:  # noqa: BLE001 - report recovery failure
                        cleanup_error = exc

            if outcome_error is not None:
                raise outcome_error
            if cleanup_error is not None:
                raise cleanup_error
            return result

    async def run_jobs(
        self,
        *,
        workflows: list[dict[str, Any]],
        config_id: str,
        workspace: Path,
        label: str = "",
        timeout_s: float = 600.0,
        progress: ProgressFn | None = None,
    ) -> dict[str, Any]:
        """Run a batch through ComfyUI's native FIFO queue with one GPU switch."""
        if not isinstance(workflows, list) or not workflows:
            raise GPUCoordinationError("ComfyUI jobs 必须是非空列表")
        if any(not isinstance(workflow, dict) or not workflow for workflow in workflows):
            raise GPUCoordinationError("每个 ComfyUI workflow 必须是非空 JSON 对象")
        try:
            timeout_s = max(1.0, min(float(timeout_s), 3600.0))
        except (TypeError, ValueError):
            timeout_s = 600.0
        workspace = Path(workspace).resolve()
        started = time.monotonic()
        await self._notify(progress, "等待 LLM 结束")
        async with self._lock:
            await self._assert_comfy_idle()
            baseline: int | None = None
            result: dict[str, Any] = {
                "config_id": config_id,
                "label": label or config_id,
                "requested_count": len(workflows),
                "completed_count": 0,
                "jobs": [],
                "errors": [],
                "cancelled_indices": [],
                "elapsed_s": 0.0,
            }
            outcome_error: BaseException | None = None
            restart_config: dict[str, Any] | None = None
            prompt_ids: list[str] = []
            try:
                await self._notify(progress, "正在停止 LLM")
                restart_config = await self._stop_llm_for_comfy()
                await self._notify(progress, f"正在生成 {len(workflows)} 张图片")
                baseline = await self._free_comfy_and_wait()
                self._comfy_baseline_vram = baseline
                self._comfy_may_be_loaded = True
                for index, workflow in enumerate(workflows, 1):
                    try:
                        prompt_ids.append(await self._submit_comfy(workflow))
                    except GPUCoordinationError as exc:
                        raise GPUCoordinationError(
                            f"提交第 {index}/{len(workflows)} 张工作流失败：{exc}"
                        ) from exc
                for index, prompt_id in enumerate(prompt_ids):
                    try:
                        history = await self._wait_for_comfy_history(
                            prompt_id, timeout_s=timeout_s
                        )
                        images = await self._download_images(
                            history, workspace=workspace, prompt_id=prompt_id
                        )
                    except Exception as exc:  # noqa: BLE001 - one bad job must not discard completed jobs
                        result["errors"].append(
                            {
                                "index": index,
                                "prompt_id": prompt_id,
                                "error": str(exc) or type(exc).__name__,
                            }
                        )
                        try:
                            await self._cancel_comfy_prompts(prompt_ids[index:])
                        except GPUCoordinationError as cancel_exc:
                            result["errors"].append(
                                {
                                    "index": index,
                                    "prompt_id": prompt_id,
                                    "error": f"取消剩余 ComfyUI 任务失败: {cancel_exc}",
                                }
                            )
                        result["cancelled_indices"] = list(
                            range(index + 1, len(prompt_ids))
                        )
                        break
                    result["jobs"].append(
                        {
                            "index": index,
                            "prompt_id": prompt_id,
                            "images": images,
                        }
                    )
            except BaseException as exc:  # noqa: BLE001 - cleanup must run for cancellation too
                outcome_error = exc
                if prompt_ids:
                    try:
                        await self._cancel_comfy_prompts(prompt_ids)
                    except BaseException as cancel_exc:  # noqa: BLE001
                        log.warning("Failed to cancel ComfyUI batch jobs: %s", cancel_exc)

            result["completed_count"] = len(result["jobs"])
            result["elapsed_s"] = round(time.monotonic() - started, 1)

            # If cancellation or an exception landed while stopping the LLM,
            # _stop_llm_for_comfy may not have returned its config to us yet.
            if restart_config is None:
                restart_config = self._llm_restart_config
            cleanup_error: BaseException | None = None
            if restart_config is not None:
                try:
                    await self._notify(progress, "正在释放 ComfyUI")
                    upper = (
                        baseline + _COMFY_RELEASE_TOLERANCE_BYTES
                        if baseline is not None
                        else self._comfy_baseline_vram
                    )
                    self._comfy_baseline_vram = await self._free_comfy_and_wait(
                        upper_bound=upper
                    )
                    self._comfy_may_be_loaded = False
                except BaseException as exc:  # noqa: BLE001 - keep LLM unloaded on failure
                    cleanup_error = exc
                    self._comfy_may_be_loaded = True

                if cleanup_error is None:
                    try:
                        await self._notify(progress, "正在恢复 LLM")
                        await self._restart_llm(restart_config)
                        self._llm_restart_config = None
                        await self._notify(progress, "生成完成")
                        # Allow the renderer to paint the terminal state before the
                        # tool result starts the next LLM model call.
                        await asyncio.sleep(0.25)
                    except BaseException as exc:  # noqa: BLE001 - report recovery failure
                        cleanup_error = exc

            if outcome_error is not None:
                raise outcome_error
            if cleanup_error is not None:
                raise cleanup_error
            return result

    @staticmethod
    async def _notify(progress: ProgressFn | None, message: str) -> None:
        if progress is None:
            return
        try:
            await progress(message)
        except Exception as exc:  # noqa: BLE001 - progress reporting must not break a job
            log.debug("GPU progress callback failed: %s", exc)
