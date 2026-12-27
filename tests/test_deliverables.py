from __future__ import annotations

import os
from pathlib import Path

import pytest

from ccwerner.core.deliverables import (
    changed_deliverable_paths,
    classify_deliverable,
    deliverable_metadata,
    snapshot_workspace,
)
from ccwerner.core.storage import Store


def test_workspace_snapshot_collects_changed_files_and_skips_noise(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    unchanged = workspace / "notes.md"
    unchanged.write_text("unchanged", encoding="utf-8")
    changed = workspace / "src" / "old.py"
    changed.parent.mkdir()
    changed.write_text("old", encoding="utf-8")
    deleted = workspace / "temp" / "deleted.txt"
    deleted.parent.mkdir()
    deleted.write_text("gone", encoding="utf-8")

    before = snapshot_workspace(workspace)
    (workspace / "outputs").mkdir()
    (workspace / "outputs" / "new.png").write_bytes(b"image")
    changed.write_text("changed", encoding="utf-8")
    deleted.unlink()

    for noisy in (
        workspace / "node_modules" / "pkg" / "index.js",
        workspace / ".git" / "HEAD",
        workspace / "__pycache__" / "code.pyc",
        workspace / "nested" / ".venv" / "binary",
        workspace / "nested" / "node_modules" / "dep.js",
        workspace / "pkg.egg-info" / "PKG-INFO",
    ):
        noisy.parent.mkdir(parents=True, exist_ok=True)
        noisy.write_text("noise", encoding="utf-8")
    (workspace / ".DS_Store").write_text("noise", encoding="utf-8")

    after = snapshot_workspace(workspace)
    assert "notes.md" in after and "notes.md" not in changed_deliverable_paths(before, after)
    assert changed_deliverable_paths(before, after) == ["outputs/new.png", "src/old.py"]
    assert not any(
        part in path
        for path in after
        for part in ("node_modules", ".git", "__pycache__", ".venv", "PKG-INFO")
    )


def test_deliverable_metadata_classifies_files_and_rejects_directories(tmp_path: Path) -> None:
    report = tmp_path / "report.pdf"
    report.write_bytes(b"%PDF" + b"x" * 27)
    metadata = deliverable_metadata(report)
    assert metadata["name"] == "report.pdf"
    assert metadata["kind"] == "pdf"
    assert metadata["size"] == 31
    assert Path(metadata["path"]) == report.resolve()
    assert metadata["mtime_ns"] > 0

    assert classify_deliverable("photo.PNG") == "image"
    assert classify_deliverable("deck.pptx") == "pptx"
    assert classify_deliverable("archive.tar.gz") == "archive"
    assert classify_deliverable("main.ts") == "code"
    assert classify_deliverable("notes.md") == "text"
    assert classify_deliverable("unknown.bin") == "other"
    with pytest.raises(ValueError, match="Not a regular file"):
        deliverable_metadata(tmp_path)


def test_store_persists_deliverables_per_run_and_marks_missing_files(tmp_path: Path) -> None:
    store = Store(tmp_path / "data")
    session = store.create_session()
    session_id = session["id"]
    first = tmp_path / "first.txt"
    first.write_text("one", encoding="utf-8")
    second = tmp_path / "second.png"
    second.write_bytes(b"png")

    first_item = deliverable_metadata(first)
    first_item["size"] = 3
    second_item = deliverable_metadata(second)
    assert store.add_deliverables(session_id, "run-a", [first_item, second_item]) == 2
    assert store.add_deliverables(
        session_id, "run-a", [{**first_item, "name": "renamed.txt", "size": 999}]
    ) == 1
    rows = store.list_deliverables(session_id, "run-a")
    assert [row["name"] for row in rows] == ["renamed.txt", "second.png"]
    assert [row["exists"] for row in rows] == [True, True]

    first.unlink()
    rows = store.list_deliverables(session_id, "run-a")
    assert rows[0]["exists"] is False

    store.add_message(session_id, "assistant", "done", run_id="run-a")
    messages = store.list_messages(session_id)
    assert messages[-1]["run_id"] == "run-a"
    assert [item["name"] for item in messages[-1]["deliverables"]] == [
        "renamed.txt",
        "second.png",
    ]

    assert store.delete_session(session_id) is True
    assert store.list_deliverables(session_id) == []


def test_snapshot_ignores_symlinks(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    target = tmp_path / "outside.txt"
    target.write_text("outside", encoding="utf-8")
    link = workspace / "linked.txt"
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation is not available on this system")
    assert "linked.txt" not in snapshot_workspace(workspace)
