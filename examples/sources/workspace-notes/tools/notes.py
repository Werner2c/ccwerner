from __future__ import annotations

from typing import Any


def outline_note(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    path = args["path"]
    text = ctx.read_text(path)
    headings = [line.strip() for line in text.splitlines() if line.lstrip().startswith("#")]
    return {"path": path, "headings": headings, "lines": len(text.splitlines())}


def create_note(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    path = args["path"]
    content = args["content"]
    result = ctx.write_text(path, content)
    return {
        "ok": True,
        "path": result.get("path", path),
        "bytes": result.get("bytes", len(content.encode("utf-8"))),
    }
