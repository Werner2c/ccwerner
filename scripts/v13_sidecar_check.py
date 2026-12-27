"""Live sidecar check for v1.3 providers, reasoning, attachments and deletion.

Requires a reachable OpenAI-compatible endpoint. Pass its values through
CCWERNER_TEST_BASE_URL, CCWERNER_TEST_MODEL and CCWERNER_TEST_API_KEY.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8/5+hHgAHggJ/PzWvWQAAAABJRU5ErkJggg=="
)


def _write_office_files(root: Path) -> dict[str, Path]:
    from docx import Document
    from openpyxl import Workbook
    from pptx import Presentation

    files: dict[str, Path] = {}
    docx_path = root / "sample.docx"
    document = Document()
    document.add_paragraph("Hello DOCX attachment")
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "key"
    table.cell(0, 1).text = "value"
    document.save(docx_path)
    files["docx"] = docx_path

    xlsx_path = root / "sample.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Data"
    sheet.append(["Name", "Value"])
    sheet.append(["alpha", "1"])
    workbook.save(xlsx_path)
    files["xlsx"] = xlsx_path

    pptx_path = root / "sample.pptx"
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[5])
    slide.shapes.title.text = "Hello PPTX attachment"
    presentation.save(pptx_path)
    files["pptx"] = pptx_path
    return files


class Client:
    def __init__(self, process: asyncio.subprocess.Process):
        self.process = process
        self._id = 0
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self.events: list[dict[str, Any]] = []
        self._event_changed = asyncio.Event()
        self._reader = asyncio.create_task(self._read_loop())

    async def _send(self, message: dict[str, Any]) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write((json.dumps(message, ensure_ascii=True) + "\n").encode("ascii"))
        await self.process.stdin.drain()

    async def _read_loop(self) -> None:
        assert self.process.stdout is not None
        while True:
            raw = await self.process.stdout.readline()
            if not raw:
                break
            message = json.loads(raw.decode("utf-8"))
            if message.get("method") == "event":
                self.events.append(message["params"])
                self._event_changed.set()
                continue
            if "method" in message and "id" in message:
                method = message["method"]
                result = (
                    {"decision": "allow_once"}
                    if method == "approval.request"
                    else {"answer": "notes/"}
                )
                await self._send({"jsonrpc": "2.0", "id": message["id"], "result": result})
                continue
            future = self._pending.pop(message.get("id"), None)
            if future is not None and not future.done():
                if "error" in message:
                    future.set_exception(
                        RuntimeError(message["error"].get("message") or "RPC error")
                    )
                else:
                    future.set_result(message.get("result"))

    async def request(self, method: str, params: dict[str, Any] | None = None) -> Any:
        self._id += 1
        request_id = self._id
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        await self._send(
            {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}}
        )
        return await asyncio.wait_for(future, timeout=180)

    async def wait_for_run(self, run_id: str, timeout: float = 300) -> dict[str, Any]:
        async def waiter() -> dict[str, Any]:
            while True:
                for event in self.events:
                    if (
                        event.get("type") in ("run.finished", "run.failed")
                        and event.get("run_id") == run_id
                    ):
                        return event
                self._event_changed.clear()
                await self._event_changed.wait()

        return await asyncio.wait_for(waiter(), timeout=timeout)

    async def wait_for_settings_providers(self) -> None:
        return None

    async def close(self) -> None:
        if self.process.stdin is not None:
            self.process.stdin.close()
        try:
            await asyncio.wait_for(self.process.wait(), timeout=15)
        except TimeoutError:
            self.process.kill()
            await self.process.wait()
        self._reader.cancel()


async def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass
    base_url = os.environ["CCWERNER_TEST_BASE_URL"].rstrip("/")
    model = os.environ["CCWERNER_TEST_MODEL"]
    api_key = os.environ["CCWERNER_TEST_API_KEY"]
    temp = Path(tempfile.mkdtemp(prefix="ccwerner-v13-"))
    ws1 = temp / "workspace-one"
    ws2 = temp / "workspace-two"
    ws1.mkdir()
    ws2.mkdir()
    env = os.environ.copy()
    env.update({"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"})
    for key in ("CCWERNER_BASE_URL", "CCWERNER_MODEL", "CCWERNER_API_KEY"):
        env.pop(key, None)
    sidecar_exe = os.environ.get("CCWERNER_SIDECAR_EXE")
    command = (
        [sidecar_exe]
        if sidecar_exe
        else [sys.executable, "-m", "ccwerner.sidecar"]
    )
    command += ["--data-dir", str(temp / "data"), "--workspace", str(ws1)]
    process = await asyncio.create_subprocess_exec(
        *command,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
        limit=8 * 1024 * 1024,
    )
    client = Client(process)
    provider_id: str | None = None
    try:
        hello = await client.request("system.hello")
        print("providers at boot:", [p["id"] for p in hello["settings"]["providers"]])
        settings = await client.request(
            "providers.create",
            {
                "name": "Live Test",
                "base_url": base_url,
                "model": model,
                "api_key": api_key,
                "supports_vision": True,
                "temperature": 0.2,
            },
        )
        provider = next(p for p in settings["providers"] if p["name"] == "Live Test")
        provider_id = provider["id"]
        test_result = await client.request("providers.test", {"provider_id": provider_id})
        print("provider test:", test_result["ok"], test_result["message"], test_result["models"][:4])
        assert test_result["ok"], test_result
        await client.request("providers.set_default", {"provider_id": provider_id})

        created = await client.request(
            "sessions.create",
            {
                "title": "V13 live check",
                "workspace": str(ws1),
                "provider_id": provider_id,
                "model": model,
                "reasoning_effort": "high",
                "permission_mode": "workspace_write",
            },
        )
        session_id = created["id"]
        print(
            "session config:",
            created.get("provider_id"),
            created.get("model"),
            created.get("reasoning_effort"),
            created.get("permission_mode"),
        )

        started = await client.request(
            "chat.send", {"session_id": session_id, "text": "只回答数字：1+1 等于几？"}
        )
        finished = await client.wait_for_run(started["run_id"])
        print("reasoning run:", finished["type"], finished.get("error", ""))
        assert finished["type"] == "run.finished", finished
        reasoning_events = [
            event for event in client.events if event.get("type") == "reasoning.delta"
        ]
        print("reasoning deltas:", len(reasoning_events))
        detail = await client.request("sessions.get", {"session_id": session_id})
        assistant = [message for message in detail["messages"] if message["role"] == "assistant"][-1]
        print("assistant content:", assistant["content"])
        print("assistant reasoning chars:", len(assistant.get("reasoning_content") or ""))
        if reasoning_events:
            assert assistant.get("reasoning_content"), "expected persisted reasoning"
        elif os.environ.get("CCWERNER_REQUIRE_REASONING") == "1":
            raise AssertionError("expected streamed reasoning")
        else:
            print(
                "note: this provider/model returned no reasoning_content for the run; "
                "deterministic capture is covered by the mock SSE check"
            )

        text_path = temp / "notes.md"
        text_path.write_text("# 标题\n\n附件正文内容。", encoding="utf-8")
        text_attachment = await client.request(
            "attachments.add",
            {"session_id": session_id, "path": str(text_path), "name": "notes.md"},
        )
        started = await client.request(
            "chat.send",
            {
                "session_id": session_id,
                "text": "请概括附件，只回答一个词。",
                "attachment_ids": [text_attachment["id"]],
            },
        )
        finished = await client.wait_for_run(started["run_id"])
        print("text attachment run:", finished["type"], finished.get("error", ""))
        assert finished["type"] == "run.finished", finished
        detail = await client.request("sessions.get", {"session_id": session_id})
        user_with_attachment = [
            message
            for message in detail["messages"]
            if message["role"] == "user" and message.get("attachments")
        ]
        print("persisted attachment messages:", len(user_with_attachment))
        assert user_with_attachment and user_with_attachment[-1]["attachments"][0]["name"] == "notes.md"

        image_path = temp / "pixel.png"
        image_path.write_bytes(PNG_BYTES)
        image_attachment = await client.request(
            "attachments.add",
            {"session_id": session_id, "path": str(image_path), "name": "pixel.png"},
        )
        print("image attachment kind:", image_attachment["kind"])
        started = await client.request(
            "chat.send",
            {
                "session_id": session_id,
                "text": "这是一个图片附件。请只回答你是否收到了图片。",
                "attachment_ids": [image_attachment["id"]],
            },
        )
        finished = await client.wait_for_run(started["run_id"])
        print("image attachment run:", finished["type"], finished.get("error", ""))
        assert finished["type"] == "run.finished", finished

        for file_name, file_path in _write_office_files(temp).items():
            office_attachment = await client.request(
                "attachments.add",
                {"session_id": session_id, "path": str(file_path), "name": file_path.name},
            )
            print(
                f"{file_name} attachment:",
                office_attachment["kind"],
                office_attachment["text_chars"],
            )
            assert office_attachment["kind"] == file_name
            assert office_attachment["text_chars"] > 0
        pdf_path = Path(__file__).resolve().parents[1] / "tests" / "assets" / "sample.pdf"
        if pdf_path.exists():
            pdf_attachment = await client.request(
                "attachments.add",
                {"session_id": session_id, "path": str(pdf_path), "name": "sample.pdf"},
            )
            print("pdf attachment:", pdf_attachment["kind"], pdf_attachment["text_chars"])
            assert pdf_attachment["kind"] == "pdf"
            assert pdf_attachment["text_chars"] > 0

        updated = await client.request(
            "sessions.update",
            {
                "session_id": session_id,
                "workspace": str(ws2),
                "permission_mode": "full_access",
                "title": "Renamed V13",
            },
        )
        print("updated session:", updated["title"], updated["permission_mode"], updated["workspace"])
        assert updated["title"] == "Renamed V13"
        assert updated["permission_mode"] == "full_access"
        assert Path(updated["workspace"]) == ws2.resolve()

        runs = await client.request("runs.list", {"session_id": session_id})
        print("runs:", len(runs))
        if runs:
            deleted = await client.request("runs.delete", {"run_id": runs[-1]["id"]})
            print("deleted one run:", deleted)
        cleared = await client.request("runs.clear")
        print("cleared logs:", cleared)
        deleted = await client.request("sessions.delete", {"session_id": session_id})
        print("deleted session:", deleted)
        assert deleted["deleted"] is True
        attachment_dir = temp / "data" / "attachments" / session_id
        print("attachment dir exists after delete:", attachment_dir.exists())
        assert not attachment_dir.exists()
    finally:
        if provider_id:
            try:
                await client.request("providers.delete", {"provider_id": provider_id})
            except Exception as exc:  # noqa: BLE001
                print("provider cleanup failed:", exc)
        await client.close()
        stderr = (
            (await process.stderr.read()).decode("utf-8", errors="replace")
            if process.stderr
            else ""
        )
    if process.returncode != 0:
        print(stderr)
        return 1
    print("v1.3 live sidecar check passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
