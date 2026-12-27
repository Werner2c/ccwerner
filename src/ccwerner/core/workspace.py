from __future__ import annotations

from pathlib import Path


class WorkspaceError(Exception):
    pass


def resolve_workspace_path(workspace: Path, path: str | Path) -> Path:
    """Resolve a path and require it to stay inside the workspace."""
    if not isinstance(path, (str, Path)) or str(path).strip() == "":
        raise WorkspaceError("Path must be a non-empty string")
    workspace = Path(workspace).resolve()
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = workspace / candidate
    try:
        resolved = candidate.resolve()
    except OSError as exc:
        raise WorkspaceError(f"Could not resolve path: {exc}") from exc
    if not resolved.is_relative_to(workspace):
        raise WorkspaceError(f"Path escapes the workspace: {path}")
    return resolved


def workspace_relative(workspace: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(Path(workspace).resolve()).as_posix()
    except ValueError:
        return str(path)


def resolve_any_path(workspace: Path, path: str | Path) -> Path:
    """Resolve a path without requiring it to stay inside the workspace."""
    if not isinstance(path, (str, Path)) or str(path).strip() == "":
        raise WorkspaceError("Path must be a non-empty string")
    workspace = Path(workspace).resolve()
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = workspace / candidate
    try:
        return candidate.resolve()
    except OSError as exc:
        raise WorkspaceError(f"Could not resolve path: {exc}") from exc
