from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from ccwerner.core.tools import _edit_file, _search_files


def _ctx(workspace: Path) -> SimpleNamespace:
    return SimpleNamespace(
        workspace=workspace,
        permission_mode="workspace_write",
        allow_outside_workspace=False,
    )


async def test_edit_file_preserves_line_endings_and_rejects_non_utf8(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    crlf = tmp_path / "crlf.txt"
    crlf.write_bytes(b"alpha\r\nbeta\r\ngamma\r\n")
    await _edit_file(ctx, "crlf.txt", "beta\ngamma", "BETA\nGAMMA")
    assert crlf.read_bytes() == b"alpha\r\nBETA\r\nGAMMA\r\n"

    lf = tmp_path / "lf.txt"
    lf.write_bytes(b"alpha\nbeta\n")
    await _edit_file(ctx, "lf.txt", "beta", "BETA")
    assert lf.read_bytes() == b"alpha\nBETA\n"

    gbk = tmp_path / "gbk.txt"
    original = "中文 abc".encode("gbk")
    gbk.write_bytes(original)
    with pytest.raises(ValueError, match="valid UTF-8"):
        await _edit_file(ctx, "gbk.txt", "abc", "xyz")
    assert gbk.read_bytes() == original


async def test_search_files_skips_symlinks_leaving_the_workspace(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("SECRET_OUTSIDE", encoding="utf-8")
    (workspace / "inside.txt").write_text("SECRET_INSIDE", encoding="utf-8")
    try:
        os.symlink(outside, workspace / "link.txt")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available for this test account")

    result = await _search_files(_ctx(workspace), "SECRET_")
    paths = {match["path"] for match in result["matches"]}
    assert "inside.txt" in paths
    assert "link.txt" not in paths
    assert all("outside" not in path for path in paths)
