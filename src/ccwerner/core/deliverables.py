from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Dependency, VCS and build-cache directories are noise for deliverables.
IGNORED_DIRECTORY_NAMES = frozenset(
    {
        ".git",
        ".ccwerner",
        ".hg",
        ".svn",
        "node_modules",
        "bower_components",
        ".venv",
        "venv",
        "env",
        ".tox",
        ".nox",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".cache",
        ".next",
        ".nuxt",
        ".svelte-kit",
        ".parcel-cache",
        ".turbo",
        ".gradle",
        ".terraform",
        ".pnpm-store",
    }
)

IGNORED_FILE_NAMES = frozenset({".ds_store", "thumbs.db", "desktop.ini"})


@dataclass(frozen=True)
class FileStamp:
    size: int
    mtime_ns: int


def _ignored_directory(name: str) -> bool:
    lowered = name.casefold()
    return lowered in IGNORED_DIRECTORY_NAMES or lowered.endswith(".egg-info")


def snapshot_workspace(root: Path) -> dict[str, FileStamp]:
    """Return metadata for ordinary files under ``root``, without following links."""
    root = Path(root).resolve()
    if not root.is_dir():
        return {}
    snapshot: dict[str, FileStamp] = {}
    stack: list[tuple[Path, tuple[str, ...]]] = [(root, ())]
    while stack:
        directory, prefix = stack.pop()
        try:
            with os.scandir(directory) as iterator:
                entries = list(iterator)
        except OSError:
            continue
        for entry in entries:
            name = entry.name
            try:
                if entry.is_symlink():
                    continue
                is_junction = getattr(entry, "is_junction", None)
                if callable(is_junction) and is_junction():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if _ignored_directory(name):
                        continue
                    stack.append((Path(entry.path), prefix + (name,)))
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
                if name.casefold() in IGNORED_FILE_NAMES:
                    continue
                stat = entry.stat(follow_symlinks=False)
                snapshot["/".join(prefix + (name,))] = FileStamp(
                    size=int(stat.st_size),
                    mtime_ns=int(stat.st_mtime_ns),
                )
            except OSError:
                continue
    return snapshot


def changed_deliverable_paths(
    before: dict[str, FileStamp],
    after: dict[str, FileStamp],
) -> list[str]:
    """Return workspace-relative paths that are new or changed since ``before``."""
    changed = [path for path, stamp in after.items() if before.get(path) != stamp]
    changed.sort(key=lambda value: (value.casefold(), value))
    return changed


def classify_deliverable(name: str) -> str:
    lowered = name.casefold()
    suffixes = lowered.split(".")
    extension = suffixes[-1] if len(suffixes) > 1 else ""
    if extension in {
        "png",
        "jpg",
        "jpeg",
        "webp",
        "gif",
        "bmp",
        "svg",
        "tif",
        "tiff",
        "ico",
        "avif",
        "heic",
    }:
        return "image"
    if extension == "pdf":
        return "pdf"
    if extension in {"doc", "docx", "odt", "rtf"}:
        return "docx"
    if extension in {"xls", "xlsx", "csv", "tsv", "ods"}:
        return "xlsx"
    if extension in {"ppt", "pptx", "odp"}:
        return "pptx"
    if lowered.endswith((".tar.gz", ".tar.bz2", ".tar.xz", ".tar.zst")):
        return "archive"
    if extension in {"zip", "rar", "7z", "tar", "gz", "tgz", "bz2", "xz", "zst"}:
        return "archive"
    if extension in {
        "py",
        "pyw",
        "js",
        "jsx",
        "ts",
        "tsx",
        "json",
        "jsonl",
        "yaml",
        "yml",
        "toml",
        "ini",
        "cfg",
        "html",
        "htm",
        "css",
        "scss",
        "less",
        "ps1",
        "bat",
        "cmd",
        "sh",
        "zsh",
        "fish",
        "sql",
        "rs",
        "c",
        "h",
        "cc",
        "cpp",
        "hpp",
        "java",
        "kt",
        "go",
        "rb",
        "php",
        "swift",
        "lua",
        "dockerfile",
    }:
        return "code"
    if extension in {"txt", "md", "markdown", "log", "xml"}:
        return "text"
    return "other"


def deliverable_metadata(path: Path) -> dict[str, Any]:
    """Resolve a regular local file and return metadata safe for persistence/UI."""
    resolved = Path(path).resolve()
    if not resolved.is_file():
        raise ValueError(f"Not a regular file: {path}")
    stat = resolved.stat()
    return {
        "path": str(resolved),
        "name": resolved.name or str(resolved),
        "kind": classify_deliverable(resolved.name),
        "size": int(stat.st_size),
        "mtime_ns": int(stat.st_mtime_ns),
    }
