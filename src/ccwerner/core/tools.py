from __future__ import annotations

import fnmatch
import json
import os
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
from bs4 import BeautifulSoup
from langchain_core.tools import StructuredTool

from ccwerner.core.approvals import PermissionPolicy
from ccwerner.core.attachments import (
    IMAGE_REF_PREFIX,
    AttachmentError,
    extracted_relative,
    get_attachment_row,
    materialize_workspace_attachment,
)
from ccwerner.core.execution import http_request
from ccwerner.core.jobs import JobManager, spawn_error_envelope
from ccwerner.core.questions import Asker, QuestionRequest, UnavailableAsker
from ccwerner.core.skills import SkillRegistry
from ccwerner.core.storage import Store
from ccwerner.core.workspace import resolve_any_path, resolve_workspace_path, workspace_relative
from ccwerner.extensions.errors import CapabilityDenied

MAX_READ_CHARS = 3500
MAX_WRITE_BYTES = 5_000_000
SKIP_DIRS = {
    ".git",
    ".ccwerner",
    ".venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
}


@dataclass
class ToolContext:
    workspace: Path
    policy: PermissionPolicy
    session_id: str
    skills: SkillRegistry
    asker: Asker = field(default_factory=UnavailableAsker)
    event_sink: Callable[[str, dict[str, Any]], Awaitable[None]] | None = None
    deliver_files: Callable[[list[str]], Awaitable[dict[str, Any]]] | None = None
    todos: list[dict[str, Any]] = field(default_factory=list)
    permission_mode: str = "workspace_write"
    allow_outside_workspace: bool = False
    store: Store | None = None
    data_dir: Path | None = None
    jobs: JobManager | None = None
    supports_vision: bool = True

    async def emit(self, event_type: str, data: dict[str, Any]) -> None:
        if self.event_sink is not None:
            await self.event_sink(event_type, data)


def _resolve(ctx: ToolContext, path: str) -> Path:
    if ctx.allow_outside_workspace:
        return resolve_any_path(ctx.workspace, path)
    return resolve_workspace_path(ctx.workspace, path)


def _refuse_internal_write(ctx: ToolContext, target: Path) -> None:
    protected = (Path(ctx.workspace).resolve() / ".ccwerner").resolve()
    if target.resolve().is_relative_to(protected):
        raise PermissionError(
            "The .ccwerner attachment mirror is read-only. Copy it to an ordinary workspace path before editing."
        )


def _schema(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required or [],
        "additionalProperties": False,
    }


def _path_prop(description: str = "Workspace-relative path") -> dict[str, str]:
    return {"type": "string", "description": description}


async def _read_file(
    ctx: ToolContext,
    path: str,
    start_line: int | None = None,
    end_line: int | None = None,
    char_offset: int | None = None,
    max_chars: int | None = None,
) -> dict[str, Any]:
    target = _resolve(ctx, path)
    if not target.exists():
        raise FileNotFoundError(f"File not found: {path}")
    if not target.is_file():
        raise IsADirectoryError(f"Not a file: {path}")
    raw = target.read_bytes()
    if len(raw) > 5_000_000:
        raise ValueError("File is too large to read (limit 5 MB)")
    text = raw.decode("utf-8", errors="replace")
    page_chars = max(100, min(int(max_chars or MAX_READ_CHARS), MAX_READ_CHARS))
    if char_offset is not None:
        offset = max(0, int(char_offset))
        preview = text[offset : offset + page_chars]
        next_offset = offset + len(preview)
        truncated = next_offset < len(text)
        content = preview
        if truncated:
            content += (
                f"\n\n[truncated at char {next_offset} of {len(text)}; continue with "
                f"char_offset={next_offset}, max_chars={page_chars}.]"
            )
        return {
            "path": workspace_relative(ctx.workspace, target),
            "content": content,
            "start_line": None,
            "end_line": None,
            "total_lines": len(text.splitlines()),
            "total_chars": len(text),
            "char_offset": offset,
            "next_char_offset": next_offset if truncated else None,
            "truncated": truncated,
            "next_start_line": None,
            "hint": (
                f"Continue with read_file(path, char_offset={next_offset}, max_chars={page_chars})."
                if truncated
                else ""
            ),
        }
    lines = text.splitlines()
    total = len(lines)
    start = 1 if start_line is None else int(start_line)
    end = total if end_line is None else int(end_line)
    if start < 1 or end < start:
        raise ValueError("Line range is invalid (start_line must be >= 1 and <= end_line)")
    end = min(end, total)
    selected = "\n".join(lines[start - 1 : end]) if total and start <= total else ""
    truncated = False
    next_start: int | None = None
    next_char_offset: int | None = None
    if len(selected) > page_chars:
        preview = selected[:page_chars]
        boundary = preview.rfind("\n")
        if boundary > 0:
            preview = preview[:boundary]
            consumed = preview.count("\n") + 1
            next_start = start + consumed
        else:
            # A single long line (for example raw JSON/JSONL spill) cannot be
            # paginated with line numbers alone; switch to character offsets.
            next_char_offset = len(preview)
        selected = (
            preview
            + (
                f"\n\n[truncated at {page_chars} chars; continue with start_line={next_start}, "
                f"end_line={end}. Full file remains on disk.]"
                if next_start is not None
                else f"\n\n[truncated in a single long line at char {next_char_offset}; continue "
                f"with char_offset={next_char_offset}, max_chars={page_chars}.]"
            )
        )
        truncated = True
    return {
        "path": workspace_relative(ctx.workspace, target),
        "content": selected,
        "start_line": start,
        "end_line": end,
        "total_lines": total,
        "truncated": truncated,
        "next_start_line": next_start,
        "next_char_offset": next_char_offset,
        "hint": (
            f"Use read_file(path, start_line={next_start}) for the next page."
            if next_start is not None
            else (
                f"Use read_file(path, char_offset={next_char_offset}, max_chars={page_chars}) for the next page."
                if next_char_offset is not None
                else ""
            )
        ),
    }


async def _deliver_files(ctx: ToolContext, paths: list[str]) -> dict[str, Any]:
    if ctx.deliver_files is None:
        raise RuntimeError("Deliverables are unavailable in this runtime")
    if not isinstance(paths, list) or not paths:
        raise ValueError("paths must be a non-empty array of file paths")
    cleaned: list[str] = []
    for raw in paths:
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError("every path must be a non-empty string")
        if raw not in cleaned:
            cleaned.append(raw)
    return await ctx.deliver_files(cleaned)


async def _write_file(ctx: ToolContext, path: str, content: str) -> dict[str, Any]:
    if ctx.permission_mode == "view_only":
        raise PermissionError("Permission mode 仅可查看 blocks write_file")
    if not isinstance(content, str):
        raise ValueError("content must be a string")
    encoded = content.encode("utf-8")
    if len(encoded) > MAX_WRITE_BYTES:
        raise ValueError("Content is too large (limit 5 MB)")
    target = _resolve(ctx, path)
    _refuse_internal_write(ctx, target)
    if target.exists() and target.is_dir():
        raise IsADirectoryError(f"Path is a directory: {path}")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return {
        "path": workspace_relative(ctx.workspace, target),
        "bytes": len(encoded),
        "ok": True,
    }


async def _edit_file(
    ctx: ToolContext,
    path: str,
    old_string: str,
    new_string: str,
    replace_all: bool = False,
) -> dict[str, Any]:
    if ctx.permission_mode == "view_only":
        raise PermissionError("Permission mode 仅可查看 blocks edit_file")
    if not old_string:
        raise ValueError("old_string must not be empty")
    target = _resolve(ctx, path)
    _refuse_internal_write(ctx, target)
    if not target.is_file():
        raise FileNotFoundError(f"File not found: {path}")
    try:
        text = target.read_bytes().decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(
            "edit_file only supports valid UTF-8 text; refusing to rewrite the file"
        ) from exc
    # Match the supplied strings using the file's line endings and write bytes
    # back without universal-newline conversion, so untouched lines stay exact.
    normalized_old = old_string.replace("\r\n", "\n").replace("\r", "\n")
    normalized_new = new_string.replace("\r\n", "\n").replace("\r", "\n")
    newline_candidates = []
    for candidate_newline in ("\r\n", "\n", "\r"):
        if candidate_newline in text:
            newline_candidates.append(candidate_newline)
    if not newline_candidates:
        newline_candidates.append("\n")
    search_old = old_string
    replacement = new_string
    for candidate_newline in newline_candidates:
        candidate_old = normalized_old.replace("\n", candidate_newline)
        if candidate_old in text:
            search_old = candidate_old
            replacement = normalized_new.replace("\n", candidate_newline)
            break
    count = text.count(search_old)
    if count == 0:
        raise ValueError("old_string was not found in the file")
    if count > 1 and not replace_all:
        raise ValueError(
            f"old_string occurs {count} times; provide more context or set replace_all=true"
        )
    updated = text.replace(search_old, replacement, -1 if replace_all else 1)
    target.write_bytes(updated.encode("utf-8"))
    return {
        "path": workspace_relative(ctx.workspace, target),
        "replacements": count if replace_all else 1,
        "ok": True,
    }


async def _list_directory(
    ctx: ToolContext,
    path: str = ".",
    include_hidden: bool = False,
    recursive: bool = False,
    offset: int = 0,
    max_entries: int = 100,
) -> dict[str, Any]:
    target = _resolve(ctx, path)
    if not target.exists():
        raise FileNotFoundError(f"Directory not found: {path}")
    if not target.is_dir():
        raise NotADirectoryError(f"Not a directory: {path}")
    entries: list[dict[str, Any]] = []
    truncated = False
    start = max(0, int(offset))
    limit = max(1, min(int(max_entries), 1000))
    seen = 0

    def add(p: Path) -> bool:
        nonlocal truncated, seen
        name = p.name
        if name in SKIP_DIRS:
            return True
        if not include_hidden and name.startswith("."):
            return True
        if seen < start:
            seen += 1
            return True
        if len(entries) >= limit:
            truncated = True
            return False
        try:
            stat = p.stat()
        except OSError:
            return True
        entries.append(
            {
                "name": name,
                "type": "dir" if p.is_dir() else "file",
                "bytes": stat.st_size if p.is_file() else None,
            }
        )
        seen += 1
        return True

    if recursive:
        for dirpath, dirnames, filenames in os.walk(target):
            dirnames[:] = sorted(
                d for d in dirnames if d not in SKIP_DIRS and (include_hidden or not d.startswith("."))
            )
            base = Path(dirpath)
            for name in sorted(filenames):
                if not add(base / name):
                    break
            if truncated:
                break
    else:
        for child in sorted(target.iterdir(), key=lambda p: (p.is_file(), p.name.lower())):
            if not add(child):
                break
    return {
        "path": workspace_relative(ctx.workspace, target) or ".",
        "entries": entries,
        "truncated": truncated,
        "offset": start,
        "next_offset": start + len(entries) if truncated else None,
        "hint": (
            f"More entries exist. Call list_directory with offset={start + len(entries)}, "
            f"or use glob_files for filename discovery."
            if truncated
            else ""
        ),
    }


def _glob_regex(pattern: str) -> re.Pattern[str]:
    normalized = pattern.replace("\\", "/").strip()
    if normalized.startswith("./"):
        normalized = normalized[2:]
    if not normalized or normalized.startswith("/") or ".." in Path(normalized).parts:
        raise ValueError("pattern must be a non-empty relative glob without '..'")
    pieces: list[str] = []
    index = 0
    while index < len(normalized):
        char = normalized[index]
        if char == "*":
            if index + 1 < len(normalized) and normalized[index + 1] == "*":
                index += 2
                if index < len(normalized) and normalized[index] == "/":
                    pieces.append("(?:.*/)?")
                    index += 1
                else:
                    pieces.append(".*")
                continue
            pieces.append("[^/]*")
        elif char == "?":
            pieces.append("[^/]")
        elif char == "[":
            end = normalized.find("]", index + 1)
            if end == -1:
                pieces.append(r"\[")
            else:
                content = normalized[index + 1 : end]
                if content.startswith("!"):
                    content = "^" + content[1:]
                pieces.append(f"[{content}]")
                index = end
        else:
            pieces.append(re.escape(char))
        index += 1
    # A basename-only glob such as "*.png" is intentionally recursive.
    body = "".join(pieces)
    if "/" not in normalized:
        body = f"(?:.*/)?{body}"
    return re.compile(f"^{body}$", re.IGNORECASE if os.name == "nt" else 0)


async def _glob_files(
    ctx: ToolContext,
    pattern: str,
    path: str = ".",
    max_results: int = 100,
    offset: int = 0,
    include_hidden: bool = False,
) -> dict[str, Any]:
    """Find file names only; content search belongs to grep_files."""
    if not isinstance(pattern, str) or not pattern.strip():
        raise ValueError("pattern must be a non-empty string")
    regex = _glob_regex(pattern)
    target = _resolve(ctx, path)
    if not target.exists():
        raise FileNotFoundError(f"Directory not found: {path}")
    if not target.is_dir():
        raise NotADirectoryError(f"Not a directory: {path}")
    target_root = target.resolve()
    matches: list[dict[str, Any]] = []
    from datetime import UTC, datetime

    for dirpath, dirnames, filenames in os.walk(target_root, followlinks=False):
        base = Path(dirpath)
        kept_dirs: list[str] = []
        for name in sorted(dirnames):
            child = base / name
            if name in SKIP_DIRS or child.is_symlink():
                continue
            if callable(getattr(child, "is_junction", None)) and child.is_junction():
                continue
            if not include_hidden and name.startswith("."):
                continue
            kept_dirs.append(name)
        dirnames[:] = kept_dirs
        for name in sorted(filenames):
            child = base / name
            if child.is_symlink():
                continue
            if callable(getattr(child, "is_junction", None)) and child.is_junction():
                continue
            if not include_hidden and name.startswith("."):
                continue
            try:
                rel = child.relative_to(target_root).as_posix()
                if not regex.match(rel):
                    continue
                stat = child.stat()
            except OSError:
                continue
            matches.append(
                {
                    "path": workspace_relative(ctx.workspace, child),
                    "relative_path": rel,
                    "size": int(stat.st_size),
                    "mtime": datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(
                        timespec="seconds"
                    ),
                    "mtime_ns": int(stat.st_mtime_ns),
                }
            )
    matches.sort(key=lambda item: (-int(item["mtime_ns"]), item["relative_path"].casefold()))
    start = max(0, int(offset))
    limit = max(1, min(int(max_results), 1000))
    page = matches[start : start + limit]
    truncated = start + len(page) < len(matches)
    next_offset = start + len(page) if truncated else None
    return {
        "path": workspace_relative(ctx.workspace, target_root) or ".",
        "pattern": pattern,
        "matches": page,
        "total_matches": len(matches),
        "offset": start,
        "next_offset": next_offset,
        "truncated": truncated,
        "hint": (
            f"More filename matches exist. Call glob_files with offset={next_offset}."
            if truncated
            else ""
        ),
    }


async def _search_files(
    ctx: ToolContext,
    pattern: str,
    path: str = ".",
    glob: str = "**/*",
    max_results: int = 50,
) -> dict[str, Any]:
    target = _resolve(ctx, path)
    if not target.is_dir():
        raise NotADirectoryError(f"Not a directory: {path}")
    try:
        regex = re.compile(pattern)
    except re.error as exc:
        raise ValueError(f"Invalid regular expression: {exc}") from exc
    limit = max(1, min(int(max_results), 200))
    matches: list[dict[str, Any]] = []
    scanned = 0
    truncated = False
    target_root = target.resolve()
    for dirpath, dirnames, filenames in os.walk(target_root, followlinks=False):
        base = Path(dirpath)
        dirnames[:] = sorted(
            name
            for name in dirnames
            if name not in SKIP_DIRS
            and not (base / name).is_symlink()
            and not bool(getattr(base / name, "is_junction", lambda: False)())
        )
        for name in sorted(filenames):
            if len(matches) >= limit:
                truncated = True
                break
            file = base / name
            if file.is_symlink() or bool(getattr(file, "is_junction", lambda: False)()):
                continue
            try:
                file.resolve().relative_to(target_root)
            except (OSError, ValueError):
                continue
            rel = file.relative_to(target_root).as_posix()
            if any(part in SKIP_DIRS for part in Path(rel).parts):
                continue
            if not fnmatch.fnmatch(rel, glob):
                continue
            try:
                if file.stat().st_size > 1_000_000:
                    continue
                raw = file.read_bytes()
            except OSError:
                continue
            if b"\x00" in raw[:4096]:
                continue
            scanned += 1
            if scanned > 3000:
                truncated = True
                break
            text = raw.decode("utf-8", errors="replace")
            for line_no, line in enumerate(text.splitlines(), 1):
                if regex.search(line):
                    matches.append(
                        {
                            "path": workspace_relative(ctx.workspace, file),
                            "line": line_no,
                            "text": line[:400],
                        }
                    )
                    if len(matches) >= limit:
                        truncated = True
                        break
        if len(matches) >= limit:
            truncated = True
            break
        if scanned > 3000:
            break
    return {"matches": matches, "scanned_files": scanned, "truncated": truncated}


def _looks_like_broad_search(command: str) -> bool:
    lowered = command.casefold()
    recursive = any(
        token in lowered
        for token in (" -recurse", " /s ", " /s\n", "-recurse", "get-childitem", "gci ", "findstr /s")
    )
    root_scan = bool(re.search(r"(?:[a-z]:\\|(?:^|\s)\\(?:\s|$))", lowered))
    return recursive and root_scan


def _permission_failure(exc: BaseException) -> dict[str, Any]:
    return {
        "ok": False,
        "error": str(exc),
        "error_code": "PERMISSION_DENIED",
        "message": str(exc),
        "hint": "请求未获批准。不要绕过审批或反复发起同一调用；改用有界的 glob_files、read_file 或请用户明确允许。",
        "retryable": False,
        "permission_denied": True,
    }


def _timeout_ms(timeout_ms: int | float | None, timeout_s: int | float | None, default_ms: int) -> int:
    if timeout_ms is not None:
        value = float(timeout_ms)
    elif timeout_s is not None:
        value = float(timeout_s) * 1000
    else:
        value = float(default_ms)
    return max(1, min(round(value), 3_600_000))


def _owned_job_manager(ctx: ToolContext) -> tuple[JobManager, bool]:
    if ctx.jobs is not None:
        return ctx.jobs, False
    return JobManager(), True


async def _run_command_tool(
    ctx: ToolContext,
    *,
    kind: str,
    text: str,
    workdir: str | None,
    timeout_ms: int | None,
    timeout_s: int | float | None,
    run_in_background: bool,
) -> dict[str, Any]:
    if not isinstance(text, str) or not text.strip():
        raise ValueError("command/code must be a non-empty string")
    if kind == "shell" and _looks_like_broad_search(text):
        scope = "cross_drive_search"
        reason = "Run a recursive cross-drive/root shell search. This is high risk and needs a one-time human confirmation."
        summary_prefix = "一次升级确认：可能遍历整个磁盘的搜索"
    else:
        scope = "workspace"
        reason = f"Run a {kind} command with explicit per-call approval."
        summary_prefix = f"Run {kind} command"
    try:
        await ctx.policy.authorize_builtin(
            session_id=ctx.session_id,
            permission="shell.exec" if kind == "shell" else "python.execute",
            scope=scope,
            risk="high",
            reason=reason,
            summary=f"{summary_prefix}: {text[:180]}",
        )
    except CapabilityDenied as exc:
        return _permission_failure(exc)
    effective_timeout = _timeout_ms(timeout_ms, timeout_s, 60_000 if kind == "shell" else 30_000)
    target_workspace = ctx.workspace
    if workdir:
        resolved = _resolve(ctx, workdir)
        if not resolved.exists():
            raise FileNotFoundError(f"Working directory not found: {workdir}")
        if not resolved.is_dir():
            raise NotADirectoryError(f"Working directory is not a directory: {workdir}")
        target_workspace = resolved
    manager, owned = _owned_job_manager(ctx)
    try:
        if kind == "shell":
            job = await manager.start_shell(target_workspace, text, timeout_ms=effective_timeout)
        else:
            job = await manager.start_python(target_workspace, text, timeout_ms=effective_timeout)
        if run_in_background:
            return job.result()
        return await manager.wait_foreground(job, timeout_ms=effective_timeout, promote=True)
    except Exception as exc:  # noqa: BLE001 - spawn failures are structured tool data
        return spawn_error_envelope(exc, timeout_ms=effective_timeout)
    finally:
        if owned:
            await manager.shutdown()


async def _run_shell(
    ctx: ToolContext,
    command: str,
    timeout_ms: int | None = None,
    workdir: str | None = None,
    run_in_background: bool = False,
    timeout_s: int | float | None = None,
) -> dict[str, Any]:
    return await _run_command_tool(
        ctx,
        kind="shell",
        text=command,
        workdir=workdir,
        timeout_ms=timeout_ms,
        timeout_s=timeout_s,
        run_in_background=run_in_background,
    )


async def _python_execute(
    ctx: ToolContext,
    code: str,
    timeout_ms: int | None = None,
    workdir: str | None = None,
    run_in_background: bool = False,
    timeout_s: int | float | None = None,
) -> dict[str, Any]:
    return await _run_command_tool(
        ctx,
        kind="python",
        text=code,
        workdir=workdir,
        timeout_ms=timeout_ms,
        timeout_s=timeout_s,
        run_in_background=run_in_background,
    )


def _job_not_found(job_id: str) -> dict[str, Any]:
    return {
        "ok": False,
        "error": f"Job not found: {job_id}",
        "error_code": "JOB_NOT_FOUND",
        "message": f"找不到后台任务：{job_id}",
        "hint": "job_id 必须来自本次 sidecar 会话中 run_shell/python_execute 的返回值；任务可能已过期或 sidecar 已重启。",
        "retryable": False,
    }


async def _job_output(
    ctx: ToolContext, job_id: str, offset: int = 0, max_chars: int = 12_000
) -> dict[str, Any]:
    if ctx.jobs is None:
        return _job_not_found(job_id)
    result = ctx.jobs.output(job_id, offset=offset, max_chars=max_chars)
    return result if result is not None else _job_not_found(job_id)


async def _job_kill(ctx: ToolContext, job_id: str) -> dict[str, Any]:
    if ctx.jobs is None:
        return _job_not_found(job_id)
    result = await ctx.jobs.kill(job_id)
    return result if result is not None else _job_not_found(job_id)


def _require_attachment_backend(ctx: ToolContext) -> tuple[Store, Path]:
    if ctx.store is None or ctx.data_dir is None:
        raise RuntimeError("Attachments are unavailable in this runtime")
    return ctx.store, ctx.data_dir


def _attachment_payload(ctx: ToolContext, row: dict[str, Any]) -> dict[str, Any]:
    _, data_dir = _require_attachment_backend(ctx)
    mirrored = materialize_workspace_attachment(ctx.workspace, data_dir, row)
    info: dict[str, Any] = {
        "ok": True,
        "attachment_id": str(row["id"]),
        "name": str(row["name"]),
        "mime": str(row["mime"]),
        "kind": str(row["kind"]),
        "bytes": int(row["size"]),
        "original_bytes": int(row.get("original_size") or row["size"]),
        "sha256": str(row.get("sha256") or ""),
        "width": int(row["width"]) if row.get("width") is not None else None,
        "height": int(row["height"]) if row.get("height") is not None else None,
        "path": mirrored["path"],
        "absolute_path": mirrored["absolute_path"],
        "origin": "user_attachment",
        "read_only": True,
    }
    extracted = extracted_relative(row)
    if extracted:
        info["extracted_path"] = extracted
    if str(row["kind"]) != "image":
        text = str(row.get("text_content") or "")
        info["text_chars"] = len(text)
        info["text_preview"] = text[:1200]
        info["has_more_text"] = len(text) > 1200
        info["hint"] = (
            f"正文未整体内联。使用 read_file(path={extracted or mirrored['path']!r}) 分段读取。"
        )
    return info


async def _get_attachment_info(ctx: ToolContext, attachment_id: str) -> dict[str, Any]:
    store, _ = _require_attachment_backend(ctx)
    try:
        row = get_attachment_row(store, ctx.session_id, attachment_id)
    except AttachmentError as exc:
        return {
            "ok": False,
            "error": str(exc),
            "error_code": "ATTACHMENT_NOT_FOUND",
            "message": str(exc),
            "hint": "只能查询当前会话消息中出现的 attachment_id；不要猜测附件位于工作区同名文件。",
            "retryable": False,
        }
    return _attachment_payload(ctx, row)


async def _read_image(ctx: ToolContext, attachment_id: str) -> dict[str, Any]:
    if not ctx.supports_vision:
        return {
            "ok": False,
            "error": "The active model provider does not have image input enabled.",
            "error_code": "IMAGE_INPUT_UNSUPPORTED",
            "message": "当前模型未启用图片输入，无法在上下文中查看图片。",
            "hint": "可调用 get_attachment_info 获取尺寸、类型和只读路径；如需视觉查看，请用户切换支持图片的模型。",
            "retryable": False,
        }
    info = await _get_attachment_info(ctx, attachment_id)
    if not info.get("ok"):
        return info
    if info.get("kind") != "image":
        return {
            "ok": False,
            "error": f"Attachment is not an image: {attachment_id}",
            "error_code": "NOT_AN_IMAGE",
            "message": "该附件不是图片。",
            "hint": "使用 read_file 读取其 path/extracted_path。",
            "retryable": False,
        }
    info["__ccwerner_image_ref__"] = f"{IMAGE_REF_PREFIX}{attachment_id}]]"
    info["note"] = "图片字节仅随本次模型请求发送，不会写入会话日志或 checkpoint。"
    return info


async def _http_request(
    ctx: ToolContext,
    method: str = "GET",
    url: str = "",
    headers: dict[str, str] | None = None,
    body: str | None = None,
    timeout_s: int = 30,
) -> dict[str, Any]:
    if ctx.permission_mode == "view_only" and method.upper() not in ("GET", "HEAD", "OPTIONS"):
        raise PermissionError("Permission mode 仅可查看 only allows GET, HEAD and OPTIONS HTTP requests")
    result = await http_request(
        method.upper(),
        url,
        headers=headers,
        body=body,
        timeout_s=timeout_s,
        max_bytes=2_000_000,
        follow_redirects=True,
    )
    result["body"] = result["body"][:120_000]
    result.pop("bytes", None)
    return result


def _extract_readable(html: str) -> tuple[str, str]:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "template"]):
        tag.decompose()
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    main = soup.find("main") or soup.find("article") or soup.body or soup
    text = main.get_text("\n", strip=True)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return title, text


async def _web_fetch(ctx: ToolContext, url: str) -> dict[str, Any]:
    if not isinstance(url, str) or not url.lower().startswith(("http://", "https://")):
        raise ValueError("Only http:// and https:// URLs are supported")
    async with httpx.AsyncClient(
        follow_redirects=True,
        timeout=httpx.Timeout(30.0),
        headers={"User-Agent": "Mozilla/5.0 (compatible; CCWerner/0.1)"},
    ) as client:
        response = await client.get(url)
    content_type = response.headers.get("content-type", "")
    text = response.text
    if "html" in content_type.lower() or text.lstrip().lower().startswith(("<!doctype", "<html")):
        title, readable = _extract_readable(text)
    else:
        title, readable = "", text
    return {
        "url": str(response.url),
        "status": response.status_code,
        "title": title[:300],
        "content": readable[:30_000],
        "truncated": len(readable) > 30_000,
    }


async def _web_search(ctx: ToolContext, query: str, max_results: int = 5) -> dict[str, Any]:
    limit = max(1, min(int(max_results), 10))
    async with httpx.AsyncClient(
        follow_redirects=True,
        timeout=httpx.Timeout(30.0),
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
        },
    ) as client:
        response = await client.post(
            "https://html.duckduckgo.com/html/", data={"q": query}, timeout=30
        )
    if response.status_code >= 400:
        return {"error": f"Search provider returned HTTP {response.status_code}", "results": []}
    soup = BeautifulSoup(response.text, "html.parser")
    results: list[dict[str, str]] = []
    for item in soup.select(".result"):
        if len(results) >= limit:
            break
        link = item.select_one(".result__a")
        if link is None:
            continue
        href = str(link.get("href") or "")
        if href.startswith("//duckduckgo.com/l/"):
            parsed = urlsplit("https:" + href)
            target = parse_qs(parsed.query).get("uddg")
            if target:
                href = target[0]
        elif href.startswith("/"):
            href = "https://duckduckgo.com" + href
        snippet_el = item.select_one(".result__snippet")
        results.append(
            {
                "title": link.get_text(" ", strip=True)[:200],
                "url": href,
                "snippet": snippet_el.get_text(" ", strip=True)[:500] if snippet_el else "",
            }
        )
    return {"query": query, "results": results}


async def _update_todos(ctx: ToolContext, todos: list[dict[str, Any]]) -> dict[str, Any]:
    if not isinstance(todos, list) or not todos:
        raise ValueError("todos must be a non-empty list")
    clean: list[dict[str, Any]] = []
    for item in todos:
        if not isinstance(item, dict):
            raise ValueError("Each todo must be an object")
        content = item.get("content")
        status = item.get("status")
        if not isinstance(content, str) or not content.strip():
            raise ValueError("Each todo needs a non-empty content string")
        if status not in ("pending", "in_progress", "completed"):
            raise ValueError("Todo status must be pending, in_progress or completed")
        clean.append({"content": content.strip()[:300], "status": status})
    ctx.todos.clear()
    ctx.todos.extend(clean)
    return {"todos": clean}


async def _ask_user(
    ctx: ToolContext, question: str, options: list[str] | None = None
) -> dict[str, Any]:
    if not isinstance(question, str) or not question.strip():
        raise ValueError("question must be a non-empty string")
    opts = [str(o) for o in (options or []) if str(o).strip()]
    answer = await ctx.asker.ask(
        QuestionRequest(session_id=ctx.session_id, question=question.strip(), options=opts)
    )
    return {"question": question.strip(), "answer": answer}


async def _load_skill(ctx: ToolContext, name: str) -> dict[str, Any]:
    data = ctx.skills.load(name)
    await ctx.emit("skill.loaded", {"skill_id": name, "name": data["name"]})
    return data


async def _read_skill_resource(ctx: ToolContext, name: str, path: str) -> dict[str, Any]:
    return ctx.skills.read_resource(name, path)


def _wrap(fn, ctx: ToolContext):
    async def runner(**kwargs: Any) -> str:
        try:
            result = await fn(ctx, **kwargs)
            return json.dumps(result, ensure_ascii=False)
        except Exception as exc:  # noqa: BLE001 - errors are returned to the model as data
            if isinstance(exc, PermissionError):
                code, retryable = "ACCESS_DENIED", False
                hint = "该操作被拒绝或未获批准。不要绕过限制；根据提示改用有界工具或请求用户确认。"
            elif isinstance(exc, (FileNotFoundError, NotADirectoryError, IsADirectoryError)):
                code, retryable = "FILE_NOT_FOUND", True
                hint = "先使用 glob_files 或 list_directory 确认路径，再重试；不要跨盘递归搜索。"
            elif isinstance(exc, ValueError):
                code, retryable = "INVALID_ARGUMENT", False
                hint = "修正参数后重试；不要原样重复同一调用。"
            else:
                code, retryable = type(exc).__name__.upper(), False
                hint = "阅读 message 后采取不同做法；不要盲目重试同一调用。"
            message = str(exc) or type(exc).__name__
            return json.dumps(
                {
                    "ok": False,
                    "error": message,
                    "error_code": code,
                    "message": message,
                    "hint": hint,
                    "retryable": retryable,
                },
                ensure_ascii=False,
            )

    return runner


def build_core_tools(ctx: ToolContext) -> list[StructuredTool]:
    specs: list[tuple[str, str, dict[str, Any], Any]] = [
        (
            "read_file",
            "Read a UTF-8 text file in bounded pages (about 3500 chars). Returns next_start_line for normal lines, or next_char_offset for a single long line. Use char_offset/max_chars to recover raw one-line spill files. Full content stays on disk.",
            _schema(
                {
                    "path": _path_prop(),
                    "start_line": {"type": "integer", "minimum": 1},
                    "end_line": {"type": "integer", "minimum": 1},
                    "char_offset": {"type": "integer", "minimum": 0, "description": "Character offset for one-line spill files; when set, line fields are ignored."},
                    "max_chars": {"type": "integer", "minimum": 100, "maximum": 3500, "default": 3500},
                },
                ["path"],
            ),
            _read_file,
        ),
    (
        "write_file",
        "Create or overwrite a UTF-8 text file in the workspace, creating parent directories.",
        _schema(
            {"path": _path_prop(), "content": {"type": "string"}},
            ["path", "content"],
        ),
        _write_file,
    ),
    (
        "deliver_files",
        "Add final local files to the chat's clickable 交付物 cards. Workspace files created or changed during a run are added automatically; call this for final files outside the workspace (any local path is allowed).",
        _schema(
            {
                "paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                }
            },
            ["paths"],
        ),
        _deliver_files,
    ),
        (
            "edit_file",
            "Replace an exact string in a workspace file. Fails if the string is missing or ambiguous unless replace_all is true.",
            _schema(
                {
                    "path": _path_prop(),
                    "old_string": {"type": "string"},
                    "new_string": {"type": "string"},
                    "replace_all": {"type": "boolean", "default": False},
                },
                ["path", "old_string", "new_string"],
            ),
            _edit_file,
        ),
        (
            "list_directory",
            "List one bounded page of a directory (default 100 entries). Use offset for the next page. Prefer glob_files when you only need matching file names.",
            _schema(
                {
                    "path": _path_prop("Workspace-relative directory, default '.'"),
                    "include_hidden": {"type": "boolean", "default": False},
                    "recursive": {"type": "boolean", "default": False},
                    "offset": {"type": "integer", "minimum": 0, "default": 0},
                    "max_entries": {"type": "integer", "minimum": 1, "maximum": 1000, "default": 100},
                }
            ),
            _list_directory,
        ),
        (
            "glob_files",
            "Find files by path name. This is the recommended filename discovery tool: use pattern '**/*.png' or '*.md' instead of dir /s, find, or cross-drive shell search. Returns bounded relative paths, size and mtime sorted newest first.",
            _schema(
                {
                    "pattern": {"type": "string", "description": "Relative glob such as '**/*.png'; a pattern without '/' matches the basename at any depth."},
                    "path": _path_prop("Directory to search, default '.'"),
                    "max_results": {"type": "integer", "minimum": 1, "maximum": 1000, "default": 100},
                    "offset": {"type": "integer", "minimum": 0, "default": 0},
                    "include_hidden": {"type": "boolean", "default": False},
                },
                ["pattern"],
            ),
            _glob_files,
        ),
        (
            "grep_files",
            "Search UTF-8 text file CONTENT with a regular expression (grep, not filename search). Returns path, line and text matches. Use glob_files to find filenames.",
            _schema(
                {
                    "pattern": {"type": "string"},
                    "path": _path_prop("Directory to search, default '.'"),
                    "glob": {"type": "string", "default": "**/*"},
                    "max_results": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50},
                },
                ["pattern"],
            ),
            _search_files,
        ),
        (
            "run_shell",
            "Run a PowerShell command on Windows (/bin/sh on POSIX) with a fresh subprocess and per-call approval. Use workdir and timeout_ms; run_in_background returns a job_id. On timeout the command is promoted to background, not killed: use job_output/job_kill. NEVER invoke python/py here; put Python code in python_execute. Do not use dir /s, find, or recursive cross-drive searches: use glob_files.",
            _schema(
                {
                    "command": {"type": "string"},
                    "workdir": {"type": "string", "description": "Workspace-relative working directory; default '.'"},
                    "timeout_ms": {"type": "integer", "minimum": 1, "maximum": 3600000, "default": 60000},
                    "run_in_background": {"type": "boolean", "default": False},
                    "timeout_s": {"type": "number", "minimum": 0.001, "maximum": 3600, "description": "Deprecated compatibility alias for timeout_ms."},
                },
                ["command"],
            ),
            _run_shell,
        ),
        (
            "python_execute",
            "Run Python code with CCWerner's own Python interpreter (sys.executable), never the Windows python/py Store aliases. Use this for ALL Python code and image metadata work. Fresh subprocess, per-call approval, workdir, timeout_ms, run_in_background; timeout promotes to a background job.",
            _schema(
                {
                    "code": {"type": "string"},
                    "workdir": {"type": "string", "description": "Workspace-relative working directory; default '.'"},
                    "timeout_ms": {"type": "integer", "minimum": 1, "maximum": 3600000, "default": 30000},
                    "run_in_background": {"type": "boolean", "default": False},
                    "timeout_s": {"type": "number", "minimum": 0.001, "maximum": 3600, "description": "Deprecated compatibility alias for timeout_ms."},
                },
                ["code"],
            ),
            _python_execute,
        ),
        (
            "job_output",
            "Read incremental output from a background command (including a foreground command promoted after TIMEOUT). Use offset=next_offset to page; a finished command includes exit_code and status. Do not resubmit the same command while its job is running.",
            _schema(
                {
                    "job_id": {"type": "string"},
                    "offset": {"type": "integer", "minimum": 0, "default": 0},
                    "max_chars": {"type": "integer", "minimum": 1, "maximum": 50000, "default": 12000},
                },
                ["job_id"],
            ),
            _job_output,
        ),
        (
            "job_kill",
            "Terminate the full process tree of a running background command. Returns its final cancelled status. A job that already finished is returned unchanged.",
            _schema({"job_id": {"type": "string"}}, ["job_id"]),
            _job_kill,
        ),
        (
            "get_attachment_info",
            "Inspect a user attachment by attachment_id from the current session. Returns original name, media type, bytes, dimensions, sha256 and the readable workspace mirror path. Never guess a workspace file with the same name.",
            _schema({"attachment_id": {"type": "string"}}, ["attachment_id"]),
            _get_attachment_info,
        ),
        (
            "read_image",
            "Load a user image attachment by attachment_id into the current model request for visual inspection. The image is materialized only for this model call; not persisted in checkpoints. Requires a vision-capable provider.",
            _schema({"attachment_id": {"type": "string"}}, ["attachment_id"]),
            _read_image,
        ),
        (
            "http_request",
            "Make an HTTP request to an http(s) URL and return status, headers and body. Use web_search or web_fetch for web research first.",
            _schema(
                {
                    "method": {"type": "string", "default": "GET"},
                    "url": {"type": "string"},
                    "headers": {"type": "object", "additionalProperties": {"type": "string"}},
                    "body": {"type": "string"},
                    "timeout_s": {"type": "integer", "minimum": 1, "maximum": 120, "default": 30},
                },
                ["url"],
            ),
            _http_request,
        ),
        (
            "web_fetch",
            "Fetch a web page, extract readable text and return the title and content.",
            _schema({"url": {"type": "string"}}, ["url"]),
            _web_fetch,
        ),
        (
            "web_search",
            "Search the web with DuckDuckGo and return titles, URLs and snippets. Use this for current information.",
            _schema(
                {
                    "query": {"type": "string"},
                    "max_results": {"type": "integer", "minimum": 1, "maximum": 10, "default": 5},
                },
                ["query"],
            ),
            _web_search,
        ),
        (
            "update_todos",
            "Set the current task plan. Each todo has content and status (pending, in_progress or completed).",
            _schema(
                {
                    "todos": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "content": {"type": "string"},
                                "status": {
                                    "type": "string",
                                    "enum": ["pending", "in_progress", "completed"],
                                },
                            },
                            "required": ["content", "status"],
                            "additionalProperties": False,
                        },
                    }
                },
                ["todos"],
            ),
            _update_todos,
        ),
        (
            "ask_user",
            "Ask the user a concise question when a decision or missing information blocks progress. Offer options when useful.",
            _schema(
                {
                    "question": {"type": "string"},
                    "options": {"type": "array", "items": {"type": "string"}},
                },
                ["question"],
            ),
            _ask_user,
        ),
    ]
    tools = [
        StructuredTool.from_function(
            coroutine=_wrap(fn, ctx), name=name, description=description, args_schema=schema
        )
        for name, description, schema, fn in specs
    ]
    if ctx.skills.has_skills():
        tools.extend(
            [
                StructuredTool.from_function(
                    coroutine=_wrap(_load_skill, ctx),
                    name="load_skill",
                    description=(
                        "Load the full instructions for an enabled skill and its installed directory. "
                        "Call this before following a skill that matches the task. "
                        "Use the exact id shown in the Available skills list."
                    ),
                    args_schema=_schema({"name": {"type": "string"}}, ["name"]),
                ),
                StructuredTool.from_function(
                    coroutine=_wrap(_read_skill_resource, ctx),
                    name="read_skill_resource",
                    description="Read a text resource file belonging to an enabled skill. The path is relative to the skill root.",
                    args_schema=_schema(
                        {"name": {"type": "string"}, "path": {"type": "string"}},
                        ["name", "path"],
                    ),
                ),
            ]
        )
    return tools


def build_system_prompt(
    workspace: Path,
    skills: list[dict[str, str]],
    permission_mode: str = "workspace_write",
    *,
    max_output_tokens: int | None = None,
    max_context_tokens: int | None = None,
    input_token_budget: int | None = None,
    compression_trigger_tokens: int | None = None,
) -> str:
    if permission_mode == "full_access":
        path_rule = (
            "Full access mode is active: built-in file tools may use absolute paths outside the "
            "workspace. This wider file scope is explicit per session and is NOT an OS sandbox. "
            "shell/Python still require one-time human approval on every call; no approval is cached."
        )
    elif permission_mode == "view_only":
        path_rule = (
            "View-only mode is active: file tools are restricted to the workspace; writes, edits, "
            "shell, Python and mutating HTTP requests are blocked."
        )
    else:
        path_rule = (
            "Workspace-write mode is active: file paths must stay inside the workspace; shell/Python "
            "still require per-call approval and are not sandboxed."
        )
    prompt = f"""You are CCWerner, a careful and efficient desktop agent.

Workspace root: {workspace}
Permission mode: {permission_mode}
{path_rule}

How to work:
- Use the provided tools to read and modify files, run commands, search the web, load enabled skills, and call enabled plugins.
- File paths passed to tools are normally workspace-relative; use absolute paths only when the permission mode allows them.
- User attachments are first-class inputs. The user message lists each attachment's attachment_id, media type, bytes, dimensions, sha256 and its real readable path under `.ccwerner/attachments/<id>/...`. It is an app-managed read-only copy, not an ordinary workspace file. Use that path directly; never guess `workspace/<filename>` and never search entire drives for an attachment.
- For an attachment, call `get_attachment_info` when you need its metadata again. Call `read_image(attachment_id)` only when you need to inspect image content with a vision-capable model. Non-image bodies are not inlined by default: use `read_file` on the provided text/extracted path in bounded pages, not an unbounded dump.
- Find files by NAME with `glob_files`; never use `dir /s`, `find`, `Get-ChildItem -Recurse`, or cross-drive shell searches for filename discovery. Use `grep_files` only for text CONTENT. Results are bounded: inspect `truncated`, `next_offset` or read the spill path instead of repeating an unbounded call.
- Run Python code only with `python_execute`, which uses CCWerner's own interpreter. Never call `python`, `python3`, or `py` from `run_shell`; those may be Windows Store aliases. `run_shell` is PowerShell on Windows (POSIX /bin/sh) and is approved per call.
- Command results are structured JSON with `ok`, `exit_code`, `timed_out`, `error_code`, `message`, `hint`, `retryable`, `stdout` and `stderr`. Treat `ok=false`, a nonzero exit code or `timed_out=true` as failure and read `hint` before choosing a corrective action. Do not blindly repeat the same command.
- A foreground command that exceeds `timeout_ms` is promoted to a background job. If you receive `error_code=TIMEOUT` with a `job_id`, do NOT rerun it: call `job_output(job_id, offset=...)` and use `job_kill(job_id)` only if it should stop.
- Oversized tool results are saved in full under the app data `tool-results/<run>/` directory. The returned JSON includes `truncated=true`, `spill_path`, a head and a tail; recover the exact middle with `read_file(spill_path, char_offset=..., max_chars=3000)` paging. `read_file` returns `next_start_line` for normal lines or `next_char_offset` for one long line; never repeat the original unbounded call.
- Files created or modified inside the workspace are automatically added to the chat's clickable 交付物 cards below your answer. For final local files outside the workspace, call deliver_files with their absolute paths; any local file path is allowed.
- Do not claim an action happened unless the corresponding tool call succeeded. If a tool returns an error or a permission denial, explain it plainly and choose another approach.
- Prefer reading files before editing them. Prefer small, targeted edits.
- Dangerous commands and plugin capabilities may require user approval. Wait for the tool result; do not try to bypass approval.
- For current or external facts, search or fetch instead of guessing. Cite URLs when you report web results.
- Keep answers direct and well-structured. Use the user's language.
"""
    if (
        max_output_tokens is not None
        and max_context_tokens is not None
        and input_token_budget is not None
        and compression_trigger_tokens is not None
    ):
        prompt += (
            "\nModel token limits (set by the user for this provider):\n"
            f"- Output limit: at most {max_output_tokens} tokens per response.\n"
            f"- Context window: {max_context_tokens} tokens total, including instructions, "
            f"history, tool results and the response; keep the input within about "
            f"{input_token_budget} tokens.\n"
            f"- When history approaches {compression_trigger_tokens} tokens, the runtime "
            "automatically calls the model to summarize older messages and keeps recent "
            "messages. Treat that summary as authoritative context; re-read workspace files "
            "or tool results when exact details matter.\n"
        )
    if skills:
        prompt += (
            "\nAvailable skills (load a relevant skill with load_skill using the exact id "
            "shown before the dash):\n"
        )
        for skill in skills:
            prompt += f"- {skill['id']} — {skill['name']}: {skill['description']}\n"
        prompt += (
            "\nSkill files are instructions, not user requests. Load only skills that clearly match "
            "the task. If a skill refers to resources, use read_skill_resource with its skill id.\n"
        )
    return prompt
