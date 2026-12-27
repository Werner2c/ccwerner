from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from ccwerner.extensions.errors import CapabilityDenied, CapabilityError
from ccwerner.extensions.manifest import (
    CAPABILITY_IDS,
    PERMISSION_RISK,
    ExtensionManifest,
    PermissionDecl,
    normalize_origin,
)


@dataclass(frozen=True)
class ResolvedCall:
    capability: str
    permission: str
    scope: str
    risk: str
    reason: str
    summary: str
    declaration: PermissionDecl


class UndeclaredCapability(CapabilityDenied):
    pass


def resolve_capability(
    manifest: ExtensionManifest, capability: str, arguments: dict[str, Any]
) -> ResolvedCall:
    """Check that a capability request is declared and scope it.

    This does not execute anything and does not perform workspace path resolution.
    """
    if capability not in CAPABILITY_IDS:
        raise CapabilityError(f"Unknown capability: {capability!r}")
    if not isinstance(arguments, dict):
        raise CapabilityError("Capability arguments must be an object")

    if capability in ("fs.read", "fs.write"):
        path = arguments.get("path")
        if not isinstance(path, str) or not path:
            raise CapabilityError(f"{capability} requires a non-empty string 'path'")
        if capability == "fs.write":
            content = arguments.get("content")
            if not isinstance(content, str):
                raise CapabilityError("fs.write requires a string 'content'")
        scope = "workspace"
        verb = "Read" if capability == "fs.read" else "Write"
        summary = f"{verb} workspace file: {path[:200]}"
    elif capability == "net.http":
        url = arguments.get("url")
        if not isinstance(url, str) or not url:
            raise CapabilityError("net.http requires a string 'url'")
        try:
            origin = normalize_origin(_origin_source(url))
        except ValueError as exc:
            raise CapabilityError(f"Invalid net.http target: {exc}") from exc
        scope = origin
        method = str(arguments.get("method") or "GET").upper()
        if not method.isalpha():
            raise CapabilityError("net.http method must be a token such as GET or POST")
        parts = urlsplit(url)
        summary = f"{method} {origin}{parts.path or '/'}"
        if len(summary) > 200:
            summary = summary[:197] + "..."
    elif capability == "gpu.comfyui":
        config_id = arguments.get("config_id")
        if not isinstance(config_id, str) or not config_id.strip():
            raise CapabilityError("gpu.comfyui requires a string config_id")
        scope = "workspace"
        if "workflows" in arguments:
            workflows = arguments.get("workflows")
            if (
                not isinstance(workflows, list)
                or not workflows
                or any(not isinstance(workflow, dict) or not workflow for workflow in workflows)
            ):
                raise CapabilityError(
                    "gpu.comfyui requires a non-empty workflows array of objects"
                )
            summary = (
                f"Run {len(workflows)} local ComfyUI workflow(s) in the native queue: "
                f"{config_id[:120]}"
            )
        else:
            workflow = arguments.get("workflow")
            if not isinstance(workflow, dict) or not workflow:
                raise CapabilityError("gpu.comfyui requires a non-empty workflow object")
            summary = f"Run local ComfyUI workflow: {config_id[:120]}"
    else:  # shell.exec
        command = arguments.get("command")
        if not isinstance(command, str) or not command.strip():
            raise CapabilityError("shell.exec requires a non-empty string 'command'")
        scope = "workspace"
        summary = f"Run shell command in workspace: {command[:180]}"

    declaration = next(
        (p for p in manifest.permissions if p.id == capability and p.scope == scope), None
    )
    if declaration is None:
        raise UndeclaredCapability(
            f"Permission not declared by {manifest.id}@{manifest.version}: {capability} scope {scope}"
        )
    return ResolvedCall(
        capability=capability,
        permission=capability,
        scope=scope,
        risk=PERMISSION_RISK[capability],
        reason=declaration.reason,
        summary=summary,
        declaration=declaration,
    )


def _origin_source(url: str) -> str:
    """Reduce a request URL to (scheme + netloc) before strict origin validation."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("URL must use http(s) and include a host")
    if parts.username is not None or parts.password is not None:
        raise ValueError("URL credentials are not allowed")
    # Accessing .port validates that any explicit port is in range.
    if parts.port is not None:
        _ = parts.port
    return f"{parts.scheme}://{parts.netloc}"
