"""Readable, bounded diagnostics for runs and the sidecar process."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import time
import uuid
import zipfile
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from ccwerner.core.storage import utcnow

_BASE64_RUN = re.compile(r"[A-Za-z0-9+/]{160,}={0,2}")
_DATA_URL = re.compile(r"data:[^;\s]+;base64,[A-Za-z0-9+/=]+")
_file_handler: logging.Handler | None = None


def safe_component(value: str, fallback: str = "item") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", value).strip("._")[:80]
    return cleaned or fallback


def redact_text(value: str, limit: int) -> str:
    redacted = _DATA_URL.sub("[data-url-redacted]", value)
    redacted = _BASE64_RUN.sub("[base64-redacted]", redacted)
    if len(redacted) > limit:
        return redacted[:limit] + f"… (+{len(redacted) - limit} chars)"
    return redacted


def args_summary(args: Any, limit: int = 700) -> str:
    try:
        text = json.dumps(args, ensure_ascii=False, default=str, separators=(",", ":"))
    except (TypeError, ValueError):
        text = str(args)
    return redact_text(text, limit)


def tool_result_summary(raw: str) -> dict[str, Any]:
    parsed: Any = None
    try:
        parsed = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        parsed = None
    if isinstance(parsed, dict):
        exit_code = parsed.get("exit_code")
        if not isinstance(exit_code, int):
            exit_code = None
        is_error = bool(
            parsed.get("is_error")
            or parsed.get("error")
            or parsed.get("ok") is False
            or parsed.get("timed_out") is True
            or parsed.get("error_code")
            or (exit_code is not None and exit_code != 0)
        )
        return {
            "is_error": is_error,
            "error_code": parsed.get("error_code")
            or ("NONZERO_EXIT" if exit_code not in (None, 0) else None)
            or ("ERROR" if parsed.get("error") else None),
            "exit_code": exit_code,
            "job_id": parsed.get("job_id"),
            "job_status": parsed.get("status"),
            "timed_out": bool(parsed.get("timed_out")),
            "message": redact_text(str(parsed.get("message") or parsed.get("error") or ""), 500),
            "hint": redact_text(str(parsed.get("hint") or ""), 500),
        }
    stripped = raw.lstrip()
    return {
        "is_error": stripped.startswith(("Error:", "Traceback ")),
        "error_code": "TOOL_ERROR" if stripped.startswith(("Error:", "Traceback ")) else None,
        "exit_code": None,
        "job_id": None,
        "job_status": None,
        "timed_out": False,
        "message": "",
        "hint": "",
    }


class RunObserver:
    """Append-only JSONL trace for one run. Never receives attachment bytes."""

    def __init__(self, data_dir: Path, run_id: str, session_id: str):
        self.data_dir = Path(data_dir)
        self.run_id = run_id
        self.session_id = session_id
        self.runs_dir = self.data_dir / "runs"
        self.path = self.runs_dir / f"{safe_component(run_id, 'run')}.jsonl"
        self._starts: dict[str, float] = {}

    def _append(self, record: dict[str, Any]) -> None:
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        record = {"ts": utcnow(), **record}
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")

    def run_started(self, *, permission_mode: str, attachment_ids: list[str]) -> None:
        self._append(
            {
                "type": "run.started",
                "run_id": self.run_id,
                "session_id": self.session_id,
                "permission_mode": permission_mode,
                "attachment_ids": attachment_ids,
                "runtime": "ccwerner",
            }
        )

    def tool_started(self, call_id: str, name: str, args: Any) -> None:
        self._starts[call_id] = time.monotonic()
        self._append(
            {
                "type": "tool.started",
                "run_id": self.run_id,
                "model_tool_call_id": call_id,
                "name": name,
                "args_summary": args_summary(args),
            }
        )

    def tool_finished(
        self,
        *,
        call_id: str,
        name: str,
        raw_text: str,
        args: Any = None,
        spill_path: str | None = None,
        processed_chars: int | None = None,
        exception: BaseException | None = None,
        cancelled: bool = False,
    ) -> dict[str, Any]:
        started = self._starts.pop(call_id, None)
        duration_ms = (
            max(0, round((time.monotonic() - started) * 1000)) if started is not None else None
        )
        summary = tool_result_summary(raw_text)
        if exception is not None:
            summary.update(
                {
                    "is_error": True,
                    "error_code": "CANCELLED" if cancelled else type(exception).__name__.upper(),
                    "message": redact_text(str(exception), 500),
                }
            )
        if cancelled:
            summary.update({"is_error": True, "error_code": "CANCELLED"})
        record = {
            "type": "tool.finished",
            "run_id": self.run_id,
            "model_tool_call_id": call_id,
            "name": name,
            "args_summary": args_summary(args) if args is not None else "",
            "duration_ms": duration_ms,
            "status": "error" if summary["is_error"] else "ok",
            **summary,
            "output_bytes": len(raw_text.encode("utf-8", errors="replace")),
            "output_chars": len(raw_text),
            "returned_chars": processed_chars if processed_chars is not None else len(raw_text),
            "truncated": spill_path is not None,
            "spill_path": spill_path,
        }
        self._append(record)
        return record

    def run_finished(self, *, status: str, tool_calls: int, error: str | None) -> None:
        self._append(
            {
                "type": "run.finished",
                "run_id": self.run_id,
                "status": status,
                "tool_calls": tool_calls,
                "error": redact_text(error or "", 800) or None,
            }
        )


def read_run_tools(data_dir: Path, run_id: str) -> list[dict[str, Any]]:
    path = Path(data_dir) / "runs" / f"{safe_component(run_id, 'run')}.jsonl"
    if not path.is_file():
        return []
    tools: list[dict[str, Any]] = []
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(record, dict) and record.get("type") == "tool.finished":
                tools.append(record)
    except OSError:
        return []
    return tools


def configure_file_logging(data_dir: Path) -> None:
    """Attach one rotating sidecar.log handler to the ccwerner logger tree."""
    global _file_handler
    logger = logging.getLogger("ccwerner")
    target = (Path(data_dir) / "logs" / "sidecar.log").resolve()
    if isinstance(_file_handler, logging.FileHandler):
        try:
            if Path(_file_handler.baseFilename).resolve() == target:
                logger.setLevel(logging.INFO)
                return
        except OSError:
            pass
        logger.removeHandler(_file_handler)
        try:
            _file_handler.close()
        except OSError:
            pass
        _file_handler = None
    target.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        target,
        maxBytes=2_000_000,
        backupCount=5,
        encoding="utf-8",
        delay=False,
    )
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    handler.setLevel(logging.INFO)
    logger.addHandler(handler)
    if logger.level == logging.NOTSET or logger.level > logging.INFO:
        logger.setLevel(logging.INFO)
    _file_handler = handler


def delete_run_artifacts(data_dir: Path, run_id: str) -> None:
    base = Path(data_dir)
    (base / "runs" / f"{safe_component(run_id, 'run')}.jsonl").unlink(missing_ok=True)
    shutil.rmtree(base / "tool-results" / safe_component(run_id, "run"), ignore_errors=True)


def clear_run_artifacts(data_dir: Path) -> None:
    base = Path(data_dir)
    for name in ("runs", "tool-results"):
        directory = base / name
        if directory.is_dir():
            for child in directory.iterdir():
                if child.is_dir():
                    shutil.rmtree(child, ignore_errors=True)
                else:
                    child.unlink(missing_ok=True)


def export_diagnostics(data_dir: Path) -> dict[str, Any]:
    """Create a zip of logs and already-redacted JSONL traces only."""
    base = Path(data_dir)
    output_dir = base / "diagnostics" / "exports"
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    target = output_dir / f"ccwerner-diagnostics-{stamp}-{uuid.uuid4().hex[:6]}.zip"
    temp = target.with_suffix(".zip.tmp")
    candidates: list[tuple[Path, str]] = []
    logs_dir = base / "logs"
    if logs_dir.is_dir():
        for path in sorted(logs_dir.glob("sidecar.log*")):
            if path.is_file():
                candidates.append((path, f"logs/{path.name}"))
    runs_dir = base / "runs"
    if runs_dir.is_dir():
        for path in sorted(runs_dir.glob("*.jsonl")):
            if path.is_file():
                candidates.append((path, f"runs/{path.name}"))
    manifest: dict[str, Any] = {
        "schema_version": 1,
        "exported_at": utcnow(),
        "included": ["rotating sidecar log", "redacted run JSONL tool summaries"],
        "excluded": [
            "app.sqlite",
            "checkpoints.sqlite",
            "attachments",
            "raw tool-result spill files",
            "provider credentials",
        ],
        "files": [],
    }
    try:
        with zipfile.ZipFile(temp, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for path, name in candidates:
                data = path.read_bytes()
                archive.writestr(name, data)
                manifest["files"].append(
                    {
                        "name": name,
                        "bytes": len(data),
                        "sha256": hashlib.sha256(data).hexdigest(),
                    }
                )
            archive.writestr(
                "manifest.json",
                json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
            )
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)
    return {
        "path": str(target),
        "bytes": target.stat().st_size,
        "file_count": len(candidates),
        "excluded": manifest["excluded"],
    }
