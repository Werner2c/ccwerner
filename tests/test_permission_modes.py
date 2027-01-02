from __future__ import annotations

from pathlib import Path

import pytest

from ccwerner.core.approvals import (
    ApprovalDecision,
    AutoApprover,
    PermissionPolicy,
    reset_current_run_id,
    set_current_run_id,
)
from ccwerner.core.skills import SkillRegistry
from ccwerner.core.tools import ToolContext, build_core_tools
from ccwerner.extensions.errors import CapabilityDenied
from ccwerner.extensions.manager import ExtensionManager


async def _install_notes(manager: ExtensionManager, example_extensions: Path, make_extension_zip):
    extension_zip = make_extension_zip(example_extensions / "workspace-notes")
    inspection = manager.inspect(extension_zip)
    granted = [{"id": p["id"], "scope": p["scope"]} for p in inspection["permissions"]]
    return await manager.install(extension_zip, granted_permissions=granted)


async def test_view_only_and_full_access_plugin_policy(
    manager: ExtensionManager, example_extensions: Path, make_extension_zip, workspace: Path, store
) -> None:
    record = await _install_notes(manager, example_extensions, make_extension_zip)
    auto = AutoApprover(ApprovalDecision.allow_once)
    view_only = PermissionPolicy(
        store=store, workspace=workspace, approver=auto, permission_mode="view_only"
    )
    token = set_current_run_id("run-mode")
    try:
        with pytest.raises(CapabilityDenied, match="仅可查看"):
            await view_only.authorize_capability(
                record, "s1", "fs.write", {"path": "a.md", "content": "x"}
            )
        with pytest.raises(CapabilityDenied, match="仅可查看"):
            await view_only.authorize_builtin(
                session_id="s1",
                permission="shell.exec",
                scope="workspace",
                risk="high",
                reason="test",
                summary="echo hi",
            )
        assert auto.requests == []
        audit = store.list_audit()
        assert any(
            row["decision"] == "denied:mode" and row["run_id"] == "run-mode" for row in audit
        )

        full_access = PermissionPolicy(
            store=store, workspace=workspace, approver=auto, permission_mode="full_access"
        )
        await full_access.authorize_capability(
            record, "s1", "fs.write", {"path": "a.md", "content": "x"}
        )
        before = len(auto.requests)
        await full_access.authorize_builtin(
            session_id="s1",
            permission="shell.exec",
            scope="workspace",
            risk="high",
            reason="test",
            summary="echo hi",
        )
        assert len(auto.requests) == before + 1
        assert auto.requests[-1].permission == "shell.exec"
        audit = store.list_audit()
        assert any(row["decision"] == "allowed:full_access" for row in audit)
        assert any(
            row["decision"] == "allowed:once"
            and row["run_id"] == "run-mode"
            and row["permission"] == "shell.exec"
            for row in audit
        )
        assert not any(
            row["decision"] == "allowed:full_access" and row["permission"] == "shell.exec"
            for row in audit
        )

        with pytest.raises(CapabilityDenied, match="not declared"):
            await full_access.authorize_capability(
                record, "s1", "net.http", {"method": "GET", "url": "https://example.com/"}
            )
    finally:
        reset_current_run_id(token)


async def test_view_only_allows_read_only_plugin_and_network(
    manager: ExtensionManager, example_extensions: Path, make_extension_zip, workspace: Path, store
) -> None:
    record = await _install_notes(manager, example_extensions, make_extension_zip)
    policy = PermissionPolicy(
        store=store,
        workspace=workspace,
        approver=AutoApprover(ApprovalDecision.allow_once),
        permission_mode="view_only",
    )
    await policy.authorize_capability(record, "s2", "fs.read", {"path": "notes/demo.md"})


async def test_tool_context_mode_restrictions(
    manager: ExtensionManager, workspace: Path, store, tmp_path: Path
) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    skills = SkillRegistry(manager)
    view_ctx = ToolContext(
        workspace=workspace,
        policy=PermissionPolicy(store=store, workspace=workspace),
        session_id="s3",
        skills=skills,
        permission_mode="view_only",
        allow_outside_workspace=False,
    )
    view_tools = {tool.name: tool for tool in build_core_tools(view_ctx)}
    write_result = await view_tools["write_file"].ainvoke(
        {"path": "blocked.txt", "content": "no"}
    )
    assert "仅可查看" in str(write_result)
    assert not (workspace / "blocked.txt").exists()

    workspace_ctx = ToolContext(
        workspace=workspace,
        policy=PermissionPolicy(store=store, workspace=workspace),
        session_id="s4",
        skills=skills,
        permission_mode="workspace_write",
        allow_outside_workspace=False,
    )
    workspace_tools = {tool.name: tool for tool in build_core_tools(workspace_ctx)}
    outside_read = await workspace_tools["read_file"].ainvoke({"path": str(outside)})
    assert "escapes the workspace" in str(outside_read)
    write_ok = await workspace_tools["write_file"].ainvoke(
        {"path": "inside.txt", "content": "ok"}
    )
    assert (workspace / "inside.txt").read_text(encoding="utf-8") == "ok"
    assert "inside.txt" in str(write_ok)

    full_ctx = ToolContext(
        workspace=workspace,
        policy=PermissionPolicy(store=store, workspace=workspace, permission_mode="full_access"),
        session_id="s5",
        skills=skills,
        permission_mode="full_access",
        allow_outside_workspace=True,
    )
    full_tools = {tool.name: tool for tool in build_core_tools(full_ctx)}
    outside_read_full = await full_tools["read_file"].ainvoke({"path": str(outside)})
    assert "secret" in str(outside_read_full)
    outside_write = await full_tools["write_file"].ainvoke(
        {"path": str(tmp_path / "outside-created.txt"), "content": "full access"}
    )
    assert (tmp_path / "outside-created.txt").read_text(encoding="utf-8") == "full access"
    assert "outside-created.txt" in str(outside_write)


def test_workspace_key_isolation_for_grants(
    manager: ExtensionManager, store, tmp_path: Path
) -> None:
    other = tmp_path / "other-workspace"
    other.mkdir()
    policy_a = PermissionPolicy(store=store, workspace=manager.workspace)
    policy_b = PermissionPolicy(store=store, workspace=other)
    assert policy_a.workspace_key != policy_b.workspace_key
