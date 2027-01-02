from __future__ import annotations

import os
from contextvars import ContextVar, Token
from dataclasses import asdict, dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from ccwerner.core.storage import Store
from ccwerner.extensions.capabilities import ResolvedCall, resolve_capability
from ccwerner.extensions.errors import CapabilityDenied, CapabilityError
from ccwerner.extensions.models import ExtensionRecord


class ApprovalDecision(str, Enum):
    allow_once = "allow_once"
    allow_session = "allow_session"
    allow_workspace = "allow_workspace"
    deny = "deny"


class PermissionMode(str, Enum):
    view_only = "view_only"
    workspace_write = "workspace_write"
    full_access = "full_access"


PERMISSION_MODES = {mode.value for mode in PermissionMode}
_current_run_id: ContextVar[str | None] = ContextVar("ccwerner_run_id", default=None)


def normalize_permission_mode(value: str | None) -> str:
    candidate = str(value or "").strip()
    return candidate if candidate in PERMISSION_MODES else PermissionMode.workspace_write.value


def set_current_run_id(run_id: str | None) -> Token[str | None]:
    return _current_run_id.set(run_id)


def reset_current_run_id(token: Token[str | None]) -> None:
    _current_run_id.reset(token)


@dataclass
class ApprovalRequest:
    session_id: str
    kind: str
    permission: str
    scope: str
    risk: str
    reason: str
    summary: str
    extension_id: str | None = None
    extension_version: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@runtime_checkable
class Approver(Protocol):
    async def request(self, request: ApprovalRequest) -> ApprovalDecision:
        ...


class DenyAllApprover:
    async def request(self, request: ApprovalRequest) -> ApprovalDecision:
        return ApprovalDecision.deny


class AutoApprover:
    """Test helper. Real desktop and CLI flows always involve a human."""

    def __init__(self, decision: ApprovalDecision = ApprovalDecision.allow_once):
        self.decision = decision
        self.requests: list[ApprovalRequest] = []

    async def request(self, request: ApprovalRequest) -> ApprovalDecision:
        self.requests.append(request)
        return self.decision


class PermissionPolicy:
    """Capability policy and audit boundary for plugins and dangerous core tools."""

    def __init__(
        self,
        *,
        store: Store,
        workspace: Path,
        approver: Approver | None = None,
        permission_mode: str = "workspace_write",
    ):
        self.store = store
        self.workspace = Path(workspace).resolve()
        self.workspace_key = os.path.normcase(str(self.workspace))
        self.approver: Approver = approver or DenyAllApprover()
        self.permission_mode = normalize_permission_mode(permission_mode)
        self._session_grants: set[tuple[str, str, str, str, str]] = set()
        self._builtin_session_grants: set[tuple[str, str, str]] = set()

    async def authorize_capability(
        self,
        record: ExtensionRecord,
        session_id: str,
        capability: str,
        arguments: dict[str, Any],
    ) -> ResolvedCall:
        try:
            resolved = resolve_capability(record.manifest, capability, arguments)
        except CapabilityError as exc:
            self.store.add_audit(
                session_id=session_id,
                extension_id=record.extension_id,
                extension_version=record.version,
                permission=capability,
                scope="undeclared",
                decision="denied:undeclared",
                summary=str(exc),
            )
            raise CapabilityDenied(str(exc)) from exc

        if self.permission_mode == PermissionMode.view_only.value:
            is_read = capability == "fs.read" or (
                capability == "net.http"
                and str(arguments.get("method") or "GET").upper() in ("GET", "HEAD", "OPTIONS")
            )
            if not is_read:
                self._audit(record, session_id, resolved, "denied:mode", mode=self.permission_mode)
                raise CapabilityDenied(
                    f"Permission mode 仅可查看 blocks {capability} ({resolved.scope})"
                )
        if self.permission_mode == PermissionMode.full_access.value:
            self._audit(record, session_id, resolved, "allowed:full_access", mode=self.permission_mode)
            return resolved

        grant_key = (
            session_id,
            record.extension_id,
            record.version,
            resolved.permission,
            resolved.scope,
        )
        if self.store.find_grant(
            self.workspace_key,
            record.extension_id,
            record.version,
            resolved.permission,
            resolved.scope,
        ):
            self._audit(record, session_id, resolved, "allowed:workspace_grant")
            return resolved
        if resolved.risk == "low":
            self._audit(record, session_id, resolved, "allowed:install_consent")
            return resolved
        if resolved.risk != "high" and grant_key in self._session_grants:
            self._audit(record, session_id, resolved, "allowed:session_grant")
            return resolved

        request = ApprovalRequest(
            session_id=session_id,
            kind="plugin",
            extension_id=record.extension_id,
            extension_version=record.version,
            permission=resolved.permission,
            scope=resolved.scope,
            risk=resolved.risk,
            reason=resolved.reason,
            summary=resolved.summary,
        )
        try:
            decision = await self.approver.request(request)
        except Exception as exc:  # noqa: BLE001
            self._audit(record, session_id, resolved, "denied:approval_failed")
            raise CapabilityDenied(f"Approval channel failed: {exc}") from exc

        if decision == ApprovalDecision.allow_workspace:
            self.store.add_grant(
                self.workspace_key,
                record.extension_id,
                record.version,
                resolved.permission,
                resolved.scope,
            )
            self._audit(record, session_id, resolved, "allowed:workspace_always")
            return resolved
        if decision == ApprovalDecision.allow_session and resolved.risk != "high":
            self._session_grants.add(grant_key)
            self._audit(record, session_id, resolved, "allowed:session")
            return resolved
        if decision in (ApprovalDecision.allow_once, ApprovalDecision.allow_session):
            self._audit(record, session_id, resolved, "allowed:once")
            return resolved
        self._audit(record, session_id, resolved, "denied")
        raise CapabilityDenied(
            f"Permission denied: {resolved.permission} ({resolved.scope}) for {record.extension_id}"
        )

    async def authorize_builtin(
        self,
        *,
        session_id: str,
        permission: str,
        scope: str,
        risk: str,
        reason: str,
        summary: str,
    ) -> None:
        if self.permission_mode == PermissionMode.view_only.value:
            self._audit_builtin(
                session_id, permission, scope, "denied:mode", summary, mode=self.permission_mode
            )
            raise CapabilityDenied(f"Permission mode 仅可查看 blocks {permission}")
        # Full access widens the built-in file-tool path boundary only. High-risk
        # shell/Python still require a fresh one-time human decision, including
        # recursive searches that would otherwise be auto-approved for the whole
        # session. This intentionally differs from plugin capability handling.
        key = (session_id, permission, scope)
        if risk != "high" and key in self._builtin_session_grants:
            self._audit_builtin(session_id, permission, scope, "allowed:session_grant", summary)
            return
        request = ApprovalRequest(
            session_id=session_id,
            kind="tool",
            permission=permission,
            scope=scope,
            risk=risk,
            reason=reason,
            summary=summary,
        )
        try:
            decision = await self.approver.request(request)
        except Exception as exc:  # noqa: BLE001
            self._audit_builtin(session_id, permission, scope, "denied:approval_failed", summary)
            raise CapabilityDenied(f"Approval channel failed: {exc}") from exc
        if risk != "high" and decision in (
            ApprovalDecision.allow_session,
            ApprovalDecision.allow_workspace,
        ):
            self._builtin_session_grants.add(key)
            self._audit_builtin(session_id, permission, scope, "allowed:session", summary)
            return
        if decision in (ApprovalDecision.allow_once, ApprovalDecision.allow_session, ApprovalDecision.allow_workspace):
            self._audit_builtin(session_id, permission, scope, "allowed:once", summary)
            return
        self._audit_builtin(session_id, permission, scope, "denied", summary)
        raise CapabilityDenied(f"Permission denied: {permission}")

    def _audit(
        self,
        record: ExtensionRecord,
        session_id: str,
        resolved: ResolvedCall,
        decision: str,
        *,
        mode: str | None = None,
    ) -> None:
        self.store.add_audit(
            session_id=session_id,
            run_id=_current_run_id.get(),
            extension_id=record.extension_id,
            extension_version=record.version,
            permission=resolved.permission,
            scope=resolved.scope,
            decision=decision,
            summary=resolved.summary + (f" [mode={mode}]" if mode else ""),
        )

    def _audit_builtin(
        self,
        session_id: str,
        permission: str,
        scope: str,
        decision: str,
        summary: str,
        *,
        mode: str | None = None,
    ) -> None:
        self.store.add_audit(
            session_id=session_id,
            run_id=_current_run_id.get(),
            extension_id=None,
            extension_version=None,
            permission=permission,
            scope=scope,
            decision=decision,
            summary=summary + (f" [mode={mode}]" if mode else ""),
        )
