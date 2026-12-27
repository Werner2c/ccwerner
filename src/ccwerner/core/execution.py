from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from typing import Any

import httpx

from ccwerner.core.process_tree import ProcessTree

MAX_SHELL_OUTPUT = 20_000
MAX_HTTP_BYTES = 2_000_000


async def _communicate_after_stop(
    process: asyncio.subprocess.Process,
    timeout: float = 2.0,
) -> tuple[bytes, bytes]:
    """Collect output after termination without letting inherited pipes hang us."""
    try:
        return await asyncio.wait_for(process.communicate(), timeout=timeout)
    except (TimeoutError, asyncio.TimeoutError):
        transport = getattr(process, "_transport", None)
        if transport is not None:
            try:
                transport.close()
            except Exception:  # noqa: BLE001 - last-resort pipe cleanup
                pass
        return b"", b""
    except (ProcessLookupError, ValueError):
        return b"", b""


async def run_shell_command(
    workspace: Path, command: str, timeout_s: int | float = 60
) -> dict[str, Any]:
    try:
        timeout = max(1.0, min(float(timeout_s), 300.0))
    except (TypeError, ValueError):
        timeout = 60.0
    subprocess_kwargs: dict[str, Any] = {
        "cwd": str(workspace),
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.PIPE,
    }
    if os.name == "nt":
        subprocess_kwargs["creationflags"] = getattr(
            asyncio.subprocess, "CREATE_NO_WINDOW", 0
        )
    else:
        subprocess_kwargs["start_new_session"] = True
    process = await asyncio.create_subprocess_shell(
        command,
        **subprocess_kwargs,
    )
    tree = ProcessTree(process)
    timed_out = False
    try:
        stdout_b, stderr_b = await asyncio.wait_for(process.communicate(), timeout=timeout)
    except (TimeoutError, asyncio.TimeoutError):
        timed_out = True
        await tree.terminate()
        stdout_b, stderr_b = await _communicate_after_stop(process)
    except asyncio.CancelledError:
        await tree.terminate()
        await _communicate_after_stop(process)
        raise
    finally:
        tree.close()
    return {
        "exit_code": process.returncode if process.returncode is not None else -1,
        "stdout": stdout_b.decode("utf-8", errors="replace")[:MAX_SHELL_OUTPUT],
        "stderr": stderr_b.decode("utf-8", errors="replace")[:MAX_SHELL_OUTPUT],
        "timed_out": timed_out,
    }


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
    workspace: Path, code: str, timeout_s: int | float = 30
) -> dict[str, Any]:
    try:
        timeout = max(1.0, min(float(timeout_s), 300.0))
    except (TypeError, ValueError):
        timeout = 30.0
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    subprocess_kwargs = {
        "cwd": str(workspace),
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.PIPE,
        "env": env,
    }
    if os.name == "nt":
        subprocess_kwargs["creationflags"] = getattr(
            asyncio.subprocess, "CREATE_NO_WINDOW", 0
        )
    else:
        subprocess_kwargs["start_new_session"] = True
    # In a PyInstaller build sys.executable is the sidecar bootloader. Use its
    # internal --python-exec entry so packaged builds run real Python code
    # instead of being parsed as sidecar CLI flags.
    interpreter_args = (
        ["--python-exec", code] if getattr(sys, "frozen", False) else ["-c", code]
    )
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        *interpreter_args,
        **subprocess_kwargs,
    )
    tree = ProcessTree(process)
    timed_out = False
    try:
        stdout_b, stderr_b = await asyncio.wait_for(process.communicate(), timeout=timeout)
    except (TimeoutError, asyncio.TimeoutError):
        timed_out = True
        await tree.terminate()
        stdout_b, stderr_b = await _communicate_after_stop(process)
    except asyncio.CancelledError:
        await tree.terminate()
        await _communicate_after_stop(process)
        raise
    finally:
        tree.close()
    return {
        "exit_code": process.returncode if process.returncode is not None else -1,
        "stdout": stdout_b.decode("utf-8", errors="replace")[:MAX_SHELL_OUTPUT],
        "stderr": stderr_b.decode("utf-8", errors="replace")[:MAX_SHELL_OUTPUT],
        "timed_out": timed_out,
    }
