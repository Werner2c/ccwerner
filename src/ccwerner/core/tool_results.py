"""Deterministic tool-result budget with recoverable raw spill files."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ccwerner.core.diagnostics import safe_component, tool_result_summary

MAX_TOOL_RESULT_CHARS = 8192
TOOL_RESULT_HEAD_CHARS = 4096
TOOL_RESULT_TAIL_CHARS = 1024


def bound_tool_result(
    raw: str,
    *,
    data_dir: Path,
    run_id: str,
    call_id: str,
) -> tuple[str, str | None]:
    """Keep complete raw output in a spill file and return a bounded JSON preview."""
    if len(raw) <= MAX_TOOL_RESULT_CHARS:
        return raw, None
    run_dir = Path(data_dir) / "tool-results" / safe_component(run_id, "run")
    run_dir.mkdir(parents=True, exist_ok=True)
    stem = safe_component(call_id, "tool")
    if stem != call_id:
        import hashlib

        stem = f"{stem}-{hashlib.sha1(call_id.encode('utf-8')).hexdigest()[:8]}"
    spill = run_dir / f"{stem}.txt"
    spill.write_text(raw, encoding="utf-8")
    summary = tool_result_summary(raw)
    parsed: dict[str, Any] = {}
    try:
        decoded = json.loads(raw)
        if isinstance(decoded, dict):
            parsed = decoded
    except json.JSONDecodeError:
        pass
    ok = parsed.get("ok")
    if not isinstance(ok, bool):
        ok = not summary["is_error"]
    preview: dict[str, Any] = {
        "ok": ok,
        "truncated": True,
        "original_chars": len(raw),
        "original_bytes": len(raw.encode("utf-8", errors="replace")),
        "spill_path": str(spill),
        "head": raw[:TOOL_RESULT_HEAD_CHARS],
        "tail": raw[-TOOL_RESULT_TAIL_CHARS:],
        "message": summary["message"]
        or "工具结果超过 8192 字符预算；完整原文已保存到 spill_path。",
        "hint": (
            "不要重复原调用。对照 head/tail 后，使用 read_file(spill_path, char_offset=..., "
            "max_chars=3000) 按字符分页读取原文；普通多行文本也可用 next_start_line 分页。"
        ),
        "error_code": summary["error_code"],
        "exit_code": summary["exit_code"],
        "timed_out": summary["timed_out"],
    }
    for key in ("status", "job_id"):
        if key in parsed:
            preview[key] = parsed[key]
    return json.dumps(preview, ensure_ascii=False), str(spill)
