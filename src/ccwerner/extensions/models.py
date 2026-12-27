from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from ccwerner.extensions.manifest import ExtensionManifest, ExtensionType, parse_manifest


@dataclass
class ExtensionRecord:
    extension_id: str
    version: str
    name: str
    description: str
    type: ExtensionType
    archive_sha256: str
    content_sha256: str
    installed_at: str
    test_status: str
    tests: dict[str, Any]
    manifest: ExtensionManifest
    install_consent: bool
    enabled: bool

    @property
    def verified(self) -> bool:
        return self.test_status == "passed"

    @property
    def needs_trust(self) -> bool:
        return bool(self.manifest.tools)

    @property
    def status(self) -> str:
        if self.test_status == "failed":
            return "failed"
        if self.test_status == "passed":
            return "verified"
        return "unverified"

    def permission_view(self) -> list[dict[str, str]]:
        return [
            {"id": p.id, "scope": p.scope, "reason": p.reason, "risk": p.risk}
            for p in self.manifest.permissions
        ]

    def to_dict(self, *, details: bool = False) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.extension_id,
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "type": self.type.value,
            "enabled": self.enabled,
            "test_status": self.test_status,
            "status": self.status,
            "verified": self.verified,
            "needs_trust": self.needs_trust,
            "install_consent": self.install_consent,
            "archive_sha256": self.archive_sha256,
            "content_sha256": self.content_sha256,
            "installed_at": self.installed_at,
            "permissions": self.permission_view(),
            "tools": [{"name": t.name, "description": t.description} for t in self.manifest.tools],
            "has_skill": bool(self.manifest.skill),
            "has_tests": bool(self.manifest.tests),
            "test_passed": int(self.tests.get("passed", 0)),
            "test_failed": int(self.tests.get("failed", 0)),
        }
        if details:
            data["manifest"] = self.manifest.model_dump(mode="json")
            data["tests"] = self.tests
        return data

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "ExtensionRecord":
        manifest = parse_manifest(json.loads(row["manifest_json"]))
        tests: dict[str, Any] = {}
        try:
            tests = json.loads(row.get("tests_json") or "{}")
        except json.JSONDecodeError:
            tests = {}
        return cls(
            extension_id=row["extension_id"],
            version=row["version"],
            name=row["name"],
            description=row["description"] or "",
            type=ExtensionType(row["type"]),
            archive_sha256=row["archive_sha256"],
            content_sha256=row["content_sha256"],
            installed_at=row["installed_at"],
            test_status=row["test_status"],
            tests=tests,
            manifest=manifest,
            install_consent=bool(row["install_consent"]),
            enabled=bool(row["enabled"]),
        )
