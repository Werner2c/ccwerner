from __future__ import annotations

import re
from pathlib import Path, PurePosixPath
from typing import Any

from ccwerner.extensions.errors import ExtensionError
from ccwerner.extensions.manager import ExtensionManager
from ccwerner.extensions.models import ExtensionRecord

MAX_SKILL_CHARS = 50_000
MAX_RESOURCE_CHARS = 200_000

# AstrBot calls its bundled skill creator "skill-creator". CCWerner ships the
# same workflow under the skill id "skill-create"; accept the common name too.
SKILL_REFERENCE_ALIASES = {
    "skill-creator": "skill-create",
}


def _normalise_skill_reference(value: str) -> str:
    return re.sub(r"[\s_]+", "-", value.strip().lower())


class SkillRegistry:
    """Read-only view of skill files in currently enabled extensions."""

    def __init__(self, manager: ExtensionManager):
        self.manager = manager
        self._records: dict[str, ExtensionRecord] = {}
        for record in manager.list_enabled():
            if record.manifest.skill:
                self._records[record.extension_id] = record

    def summaries(self) -> list[dict[str, str]]:
        return [
            {
                "id": record.extension_id,
                "name": record.name,
                "description": record.description
                or "No description in manifest. Load the skill to learn when to use it.",
            }
            for record in self._records.values()
        ]

    def has_skills(self) -> bool:
        return bool(self._records)

    def _get(self, skill_id: str) -> ExtensionRecord:
        record = self._records.get(skill_id)
        if record is not None:
            return record
        normalized = _normalise_skill_reference(skill_id)
        matches = [
            candidate
            for candidate in self._records.values()
            if normalized in {
                _normalise_skill_reference(candidate.extension_id),
                _normalise_skill_reference(candidate.name),
            }
        ]
        if len(matches) == 1:
            return matches[0]
        alias_id = SKILL_REFERENCE_ALIASES.get(normalized)
        if alias_id and alias_id in self._records:
            return self._records[alias_id]
        available = ", ".join(
            f"{candidate.extension_id} ({candidate.name})"
            for candidate in sorted(
                self._records.values(), key=lambda item: item.extension_id.lower()
            )
        )
        raise ExtensionError(
            f"Unknown or disabled skill: {skill_id}. Available enabled skills: "
            f"{available or 'none'}"
        )

    def _package_dir(self, record: ExtensionRecord) -> Path:
        self.manager.verify_installed(record)
        return self.manager.installed_dir(record.extension_id, record.version)

    def load(self, skill_id: str) -> dict[str, Any]:
        record = self._get(skill_id)
        package_dir = self._package_dir(record)
        assert record.manifest.skill is not None
        content = (package_dir / Path(*PurePosixPath(record.manifest.skill).parts)).read_text(
            encoding="utf-8"
        )
        return {
            "id": record.extension_id,
            "name": record.name,
            "version": record.version,
            "directory": str(package_dir),
            "content": content[:MAX_SKILL_CHARS],
            "truncated": len(content) > MAX_SKILL_CHARS,
        }

    def read_resource(self, skill_id: str, path: str) -> dict[str, Any]:
        record = self._get(skill_id)
        if not isinstance(path, str) or not path or "\\" in path:
            raise ExtensionError("Resource path must be a relative posix path")
        pure = PurePosixPath(path)
        if pure.is_absolute() or ".." in pure.parts or "." in pure.parts:
            raise ExtensionError("Resource path must stay inside the skill package")
        package_dir = self._package_dir(record)
        target = (package_dir / Path(*pure.parts)).resolve()
        if not target.is_relative_to(package_dir.resolve()):
            raise ExtensionError("Resource path escapes the skill package")
        if not target.is_file():
            raise ExtensionError(f"Skill resource not found: {path}")
        if target.suffix.lower() in {".exe", ".dll", ".pyd", ".so", ".zip"}:
            raise ExtensionError("Binary skill resources cannot be loaded as text")
        text = target.read_text(encoding="utf-8", errors="replace")
        return {
            "id": record.extension_id,
            "path": pure.as_posix(),
            "content": text[:MAX_RESOURCE_CHARS],
            "truncated": len(text) > MAX_RESOURCE_CHARS,
        }
