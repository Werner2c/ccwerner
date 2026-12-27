from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from ccwerner.core.approvals import (
    ApprovalDecision,
    AutoApprover,
    PermissionPolicy,
)
from ccwerner.extensions.errors import CapabilityDenied, ExtensionTamperedError
from ccwerner.extensions.manager import ExtensionManager
from ccwerner.extensions.plugin_runtime import PluginToolSession, build_plugin_tools


async def _install_notes(manager: ExtensionManager, example_extensions: Path, make_extension_zip):
    extension_zip = make_extension_zip(example_extensions / "workspace-notes")
    inspection = manager.inspect(extension_zip)
    granted = [{"id": p["id"], "scope": p["scope"]} for p in inspection["permissions"]]
    return await manager.install(extension_zip, granted_permissions=granted)


async def test_plugin_tools_call_broker_and_cache_session_grant(
    manager: ExtensionManager, example_extensions: Path, make_extension_zip, workspace: Path, store
) -> None:
    record = await _install_notes(manager, example_extensions, make_extension_zip)
    auto = AutoApprover(ApprovalDecision.allow_once)
    policy = PermissionPolicy(store=store, workspace=workspace, approver=auto)
    session = PluginToolSession(manager=manager, policy=policy, session_id="s1")
    try:
        tools = {t.name: t for t in build_plugin_tools([record], session)}
        assert set(tools) == {
            "workspace-notes__outline_note",
            "workspace-notes__create_note",
        }
        note = workspace / "notes" / "demo.md"
        note.parent.mkdir()
        note.write_text("# Title\n\nBody\n\n## Plan\n", encoding="utf-8")

        outline = await tools["workspace-notes__outline_note"].ainvoke({"path": "notes/demo.md"})
        outline_data = json.loads(outline)
        assert outline_data["headings"] == ["# Title", "## Plan"]
        assert outline_data["lines"] == 5
        # fs.read is low risk and allowed by install consent without a prompt.
        assert auto.requests == []

        first = await tools["workspace-notes__create_note"].ainvoke(
            {"path": "notes/new.md", "content": "# New\n"}
        )
        assert json.loads(first)["ok"] is True
        assert (workspace / "notes" / "new.md").read_text(encoding="utf-8") == "# New\n"
        assert len(auto.requests) == 1
        req = auto.requests[0]
        assert (req.permission, req.scope, req.risk, req.kind) == (
            "fs.write",
            "workspace",
            "medium",
            "plugin",
        )
        assert req.extension_id == "workspace-notes"

        # allow_once is not cached; allow_session is cached for the session.
        auto.decision = ApprovalDecision.allow_session
        await tools["workspace-notes__create_note"].ainvoke(
            {"path": "notes/two.md", "content": "# Two\n"}
        )
        assert len(auto.requests) == 2
        await tools["workspace-notes__create_note"].ainvoke(
            {"path": "notes/three.md", "content": "# Three\n"}
        )
        assert len(auto.requests) == 2
    finally:
        await session.close()
    audit = store.list_audit()
    decisions = {row["decision"] for row in audit}
    assert "allowed:install_consent" in decisions
    assert "allowed:session" in decisions


async def test_plugin_tool_roundtrips_unicode_content(
    manager: ExtensionManager, example_extensions: Path, make_extension_zip, workspace: Path, store
) -> None:
    record = await _install_notes(manager, example_extensions, make_extension_zip)
    policy = PermissionPolicy(
        store=store,
        workspace=workspace,
        approver=AutoApprover(ApprovalDecision.allow_once),
    )
    session = PluginToolSession(manager=manager, policy=policy, session_id="unicode")
    try:
        tools = {t.name: t for t in build_plugin_tools([record], session)}
        content = "# 本地笔记\n\n中文内容，包含 emoji 👋 和引号「」。\n"
        result = await tools["workspace-notes__create_note"].ainvoke(
            {"path": "notes/unicode.md", "content": content}
        )
        assert json.loads(result)["ok"] is True
        assert (workspace / "notes" / "unicode.md").read_text(encoding="utf-8") == content
        outline = await tools["workspace-notes__outline_note"].ainvoke(
            {"path": "notes/unicode.md"}
        )
        assert json.loads(outline)["headings"] == ["# 本地笔记"]
    finally:
        await session.close()


async def test_plugin_worker_serializes_concurrent_tools_and_cleans_up_one_worker(
    manager: ExtensionManager, example_extensions: Path, make_extension_zip, workspace: Path, store
) -> None:
    record = await _install_notes(manager, example_extensions, make_extension_zip)
    policy = PermissionPolicy(
        store=store,
        workspace=workspace,
        approver=AutoApprover(ApprovalDecision.allow_once),
    )
    session = PluginToolSession(manager=manager, policy=policy, session_id="concurrent")
    try:
        tools = {tool.name: tool for tool in build_plugin_tools([record], session)}
        note = workspace / "notes" / "concurrent.md"
        note.parent.mkdir()
        note.write_text("# Concurrent\n\nBody\n", encoding="utf-8")
        results = await asyncio.gather(
            tools["workspace-notes__outline_note"].ainvoke({"path": "notes/concurrent.md"}),
            tools["workspace-notes__outline_note"].ainvoke({"path": "notes/concurrent.md"}),
        )
        for raw in results:
            parsed = json.loads(raw)
            assert "error" not in parsed
            assert parsed["headings"] == ["# Concurrent"]
        assert len(session._workers) == 1
    finally:
        await session.close()


async def test_installed_python_cache_file_is_treated_as_tampering(
    manager: ExtensionManager, example_extensions: Path, make_extension_zip, workspace: Path
) -> None:
    record = await _install_notes(manager, example_extensions, make_extension_zip)
    cache = manager.installed_dir(record.extension_id, record.version) / "tools" / "__pycache__"
    cache.mkdir()
    (cache / "notes.cpython-313.pyc").write_bytes(b"forged")
    with pytest.raises(ExtensionTamperedError, match="Python cache"):
        manager.verify_installed(record)


async def test_plugin_permission_denied(
    manager: ExtensionManager, example_extensions: Path, make_extension_zip, workspace: Path, store
) -> None:
    record = await _install_notes(manager, example_extensions, make_extension_zip)
    auto = AutoApprover(ApprovalDecision.deny)
    policy = PermissionPolicy(store=store, workspace=workspace, approver=auto)
    session = PluginToolSession(manager=manager, policy=policy, session_id="s2")
    try:
        tools = {t.name: t for t in build_plugin_tools([record], session)}
        result = await tools["workspace-notes__create_note"].ainvoke(
            {"path": "denied.md", "content": "no"}
        )
    finally:
        await session.close()
    assert "Permission denied: fs.write" in result
    assert not (workspace / "denied.md").exists()
    assert any(row["decision"] == "denied" for row in store.list_audit())


async def test_workspace_escape_is_blocked_even_with_permission(
    manager: ExtensionManager, example_extensions: Path, make_extension_zip, workspace: Path, store, tmp_path: Path
) -> None:
    record = await _install_notes(manager, example_extensions, make_extension_zip)
    (tmp_path / "outside.md").write_text("# Secret\n", encoding="utf-8")
    auto = AutoApprover(ApprovalDecision.allow_once)
    policy = PermissionPolicy(store=store, workspace=workspace, approver=auto)
    session = PluginToolSession(manager=manager, policy=policy, session_id="s3")
    try:
        tools = {t.name: t for t in build_plugin_tools([record], session)}
        result = await tools["workspace-notes__outline_note"].ainvoke(
            {"path": "../outside.md"}
        )
    finally:
        await session.close()
    assert "escapes the workspace" in result
    assert "Secret" not in result


async def test_undeclared_capability_is_denied(
    manager: ExtensionManager, example_extensions: Path, make_extension_zip, workspace: Path, store
) -> None:
    record = await _install_notes(manager, example_extensions, make_extension_zip)
    auto = AutoApprover(ApprovalDecision.allow_once)
    policy = PermissionPolicy(store=store, workspace=workspace, approver=auto)
    with pytest.raises(CapabilityDenied, match="not declared"):
        await policy.authorize_capability(
            record,
            "s4",
            "net.http",
            {"method": "GET", "url": "https://example.com/"},
        )
    assert auto.requests == []
    assert any(row["decision"] == "denied:undeclared" for row in store.list_audit())


def test_high_risk_session_decision_is_not_cached(store, workspace: Path) -> None:
    import asyncio

    auto = AutoApprover(ApprovalDecision.allow_session)
    policy = PermissionPolicy(store=store, workspace=workspace, approver=auto)

    async def run() -> None:
        for _ in range(2):
            await policy.authorize_builtin(
                session_id="s5",
                permission="shell.exec",
                scope="workspace",
                risk="high",
                reason="test",
                summary="echo hi",
            )

    asyncio.run(run())
    assert len(auto.requests) == 2
