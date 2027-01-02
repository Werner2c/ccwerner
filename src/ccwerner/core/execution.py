from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx

from ccwerner.core.jobs import JobManager

MAX_SHELL_OUTPUT = 20_000
MAX_HTTP_BYTES = 2_000_000


async def run_shell_command(
    workspace: Path,
    command: str,
    timeout_s: int | float = 60,
    *,
    workdir: Path | None = None,
    promote_on_timeout: bool = False,
) -> dict[str, Any]:
    """Run one command; direct callers default to terminating on timeout.

    Agent tools pass ``promote_on_timeout=True`` through their persistent
    JobManager. This low-level API keeps deterministic cleanup semantics for
    callers that explicitly wait for one bounded command.
    """
    try:
        timeout = max(1.0, min(float(timeout_s), 300.0))
    except (TypeError, ValueError):
        timeout = 60.0
    manager = JobManager()
    try:
        job = await manager.start_shell(
            Path(workdir or workspace), command, timeout_ms=round(timeout * 1000)
        )
        result = await manager.wait_foreground(
            job, timeout_ms=round(timeout * 1000), promote=promote_on_timeout
        )
    finally:
        await manager.shutdown()
    result["stdout"] = str(result.get("stdout") or "")[:MAX_SHELL_OUTPUT]
    result["stderr"] = str(result.get("stderr") or "")[:MAX_SHELL_OUTPUT]
    return result


async def http_request(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    body: str | None = None,
    timeout_s: int | float = 30,
    max_bytes: int = MAX_HTTP_BYTES,
    follow_redirects: bool = False,
) -> dict[str, Any]:
    """Perform an HTTP request without following redirects.

    Plugin callers get this behavior; built-in tools either accept the 3xx response
    or handle redirects explicitly in their own implementation.
    """
    verb = method.upper()
    if not verb.isalpha():
        raise ValueError("HTTP method must be an alphabetic token")
    if not isinstance(url, str) or not url.lower().startswith(("http://", "https://")):
        raise ValueError("Only http:// and https:// URLs are supported")
    clean_headers: dict[str, str] = {}
    if headers is not None:
        if not isinstance(headers, dict):
            raise ValueError("headers must be an object of strings")
        for key, value in headers.items():
            if not isinstance(key, str) or not isinstance(value, str):
                raise ValueError("headers must be an object of strings")
            if key.lower() in {"host", "content-length", "transfer-encoding", "connection"}:
                continue
            clean_headers[key] = value
    try:
        timeout = max(1.0, min(float(timeout_s), 120.0))
    except (TypeError, ValueError):
        timeout = 30.0
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(timeout),
        follow_redirects=follow_redirects,
        headers={"User-Agent": "CCWerner/0.1 (+capability broker)"},
    ) as client:
        async with client.stream(
            verb,
            url,
            headers=clean_headers,
            content=body.encode("utf-8") if isinstance(body, str) else None,
        ) as response:
            chunks: list[bytes] = []
            size = 0
            truncated = False
            async for chunk in response.aiter_bytes():
                remaining = max_bytes - size
                if remaining <= 0:
                    truncated = True
                    break
                if len(chunk) > remaining:
                    chunks.append(chunk[:remaining])
                    size += remaining
                    truncated = True
                    break
                chunks.append(chunk)
                size += len(chunk)
            raw = b"".join(chunks)
            text = raw.decode("utf-8", errors="replace")
            return {
                "status": response.status_code,
                "headers": dict(response.headers),
                "body": text,
                "bytes": size,
                "truncated": truncated,
            }


async def run_python_code(
    workspace: Path,
    code: str,
    timeout_s: int | float = 30,
    *,
    workdir: Path | None = None,
    promote_on_timeout: bool = False,
) -> dict[str, Any]:
    try:
        timeout = max(1.0, min(float(timeout_s), 300.0))
    except (TypeError, ValueError):
        timeout = 30.0
    manager = JobManager()
    try:
        job = await manager.start_python(
            Path(workdir or workspace), code, timeout_ms=round(timeout * 1000)
        )
        result = await manager.wait_foreground(
            job, timeout_ms=round(timeout * 1000), promote=promote_on_timeout
        )
    finally:
        await manager.shutdown()
    result["stdout"] = str(result.get("stdout") or "")[:MAX_SHELL_OUTPUT]
    result["stderr"] = str(result.get("stderr") or "")[:MAX_SHELL_OUTPUT]
    return result
