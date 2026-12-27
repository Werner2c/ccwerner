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
from ccwerner.core.execution import http_request, run_python_code, run_shell_command
from ccwerner.core.questions import Asker, QuestionRequest, UnavailableAsker
from ccwerner.core.skills import SkillRegistry
from ccwerner.core.workspace import resolve_any_path, resolve_workspace_path, workspace_relative
from ccwerner.extensions.errors import CapabilityDenied

MAX_READ_CHARS = 200_000
MAX_WRITE_BYTES = 5_000_000
SKIP_DIRS = {".git", ".venv", "node_modules", "__pycache__", ".pytest_cache", ".mypy_cache"}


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

    async def emit(self, event_type: str, data: dict[str, Any]) -> None:
        if self.event_sink is not None:
            await self.event_sink(event_type, data)


def _resolve(ctx: ToolContext, path: str) -> Path:
    if ctx.allow_outside_workspace:
        return resolve_any_path(ctx.workspace, path)
    return resolve_workspace_path(ctx.workspace, path)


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
    lines = text.splitlines()
    total = len(lines)
    start = 1 if start_line is None else int(start_line)
    end = total if end_line is None else int(end_line)
    if start < 1 or end < start:
        raise ValueError("Line range is invalid (start_line must be >= 1 and <= end_line)")
    end = min(end, total)
    selected = "\n".join(lines[start - 1 : end]) if total and start <= total else ""
    truncated = False
    if len(selected) > MAX_READ_CHARS:
        selected = selected[:MAX_READ_CHARS]
        truncated = True
    return {
        "path": workspace_relative(ctx.workspace, target),
        "content": selected,
        "start_line": start,
        "end_line": end,
        "total_lines": total,
        "truncated": truncated,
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
    ctx: ToolContext, path: str = ".", include_hidden: bool = False, recursive: bool = False
) -> dict[str, Any]:
    target = _resolve(ctx, path)
    if not target.exists():
        raise FileNotFoundError(f"Directory not found: {path}")
    if not target.is_dir():
        raise NotADirectoryError(f"Not a directory: {path}")
    entries: list[dict[str, Any]] = []
    truncated = False

    def add(p: Path) -> None:
        nonlocal truncated
        name = p.name
        if name in SKIP_DIRS:
            return
        if not include_hidden and name.startswith("."):
            return
        if len(entries) >= 300:
            truncated = True
            return
        try:
            stat = p.stat()
        except OSError:
            return
        entries.append(
            {
                "name": name,
                "type": "dir" if p.is_dir() else "file",
                "bytes": stat.st_size if p.is_file() else None,
            }
        )

    if recursive:
        count = 0
        for dirpath, dirnames, filenames in os.walk(target):
            dirnames[:] = sorted(
                d for d in dirnames if d not in SKIP_DIRS and (include_hidden or not d.startswith("."))
            )
            base = Path(dirpath)
            for name in sorted(filenames):
                add(base / name)
                count += 1
                if count > 2000:
                    break
            if count > 2000:
                break
    else:
        for child in sorted(target.iterdir(), key=lambda p: (p.is_file(), p.name.lower())):
            add(child)
    return {
        "path": workspace_relative(ctx.workspace, target) or ".",
        "entries": entries,
        "truncated": truncated,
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


async def _run_shell(ctx: ToolContext, command: str, timeout_s: int = 60) -> dict[str, Any]:
    try:
        await ctx.policy.authorize_builtin(
            session_id=ctx.session_id,
            permission="shell.exec",
            scope="workspace",
            risk="high",
            reason="Run a shell command in the agent workspace.",
            summary=f"Run shell command in workspace: {command[:180]}",
        )
    except CapabilityDenied as exc:
        return {"error": str(exc), "permission_denied": True}
    return await run_shell_command(ctx.workspace, command, timeout_s)


async def _python_execute(ctx: ToolContext, code: str, timeout_s: int = 30) -> dict[str, Any]:
    try:
        await ctx.policy.authorize_builtin(
            session_id=ctx.session_id,
            permission="python.execute",
            scope="workspace",
            risk="high",
            reason="Execute Python code in the agent workspace.",
            summary=f"Execute Python code in workspace: {code[:180]}",
        )
    except CapabilityDenied as exc:
        return {"error": str(exc), "permission_denied": True}
    return await run_python_code(ctx.workspace, code, timeout_s)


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
            return json.dumps({"error": str(exc) or type(exc).__name__}, ensure_ascii=False)

    return runner


def build_core_tools(ctx: ToolContext) -> list[StructuredTool]:
    specs: list[tuple[str, str, dict[str, Any], Any]] = [
        (
            "read_file",
            "Read a UTF-8 text file from the workspace. Optionally restrict to a line range.",
            _schema(
                {
                    "path": _path_prop(),
                    "start_line": {"type": "integer", "minimum": 1},
                    "end_line": {"type": "integer", "minimum": 1},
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
            "List files and directories inside the workspace. Hidden entries and heavy folders are skipped by default.",
            _schema(
                {
                    "path": _path_prop("Workspace-relative directory, default '.'"),
                    "include_hidden": {"type": "boolean", "default": False},
                    "recursive": {"type": "boolean", "default": False},
                }
            ),
            _list_directory,
        ),
        (
            "search_files",
            "Search text files in the workspace with a regular expression. Returns path, line and text matches.",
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
            "Run a shell command in the workspace. This requires user approval and returns exit code, stdout and stderr.",
            _schema(
                {
                    "command": {"type": "string"},
                    "timeout_s": {"type": "integer", "minimum": 1, "maximum": 300, "default": 60},
                },
                ["command"],
            ),
            _run_shell,
        ),
        (
            "python_execute",
            "Execute Python code in a fresh subprocess with the workspace as cwd. This requires user approval.",
            _schema(
                {
                    "code": {"type": "string"},
                    "timeout_s": {"type": "integer", "minimum": 1, "maximum": 300, "default": 30},
                },
                ["code"],
            ),
            _python_execute,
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
            "workspace; shell/Python are auto-approved and are NOT sandboxed to the workspace."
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
