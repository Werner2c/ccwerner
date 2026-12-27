from __future__ import annotations

import json
from pathlib import Path

import pytest

from ccwerner.extensions.errors import (
    ConsentError,
    ExtensionNotVerifiedError,
    ExtensionTamperedError,
    VersionExistsError,
)
from ccwerner.extensions.manager import ExtensionManager


def _permissions(record_permissions: list[dict]) -> list[dict[str, str]]:
    return [{"id": p["id"], "scope": p["scope"]} for p in record_permissions]


async def test_inspect_and_install_skill_extension(
    manager: ExtensionManager, example_extensions: Path, make_extension_zip, tmp_path: Path
) -> None:
    extension_zip = make_extension_zip(example_extensions / "repo-conventions", "repo.ccwplugin.zip")
    inspection = manager.inspect(extension_zip)
    assert inspection["manifest"]["id"] == "repo-conventions"
    assert inspection["permissions"] == []
    assert inspection["has_tests"] is True
    assert inspection["needs_trust"] is False

    record = await manager.install(extension_zip, granted_permissions=[])
    assert record.verified and record.enabled
    assert (manager.installed_dir("repo-conventions", "1.0.0") / "SKILL.md").is_file()
    assert len(manager.list_extensions()) == 1
    assert record.test_status == "passed"
    assert record.tests["passed"] == 1

    with pytest.raises(VersionExistsError):
        await manager.install(extension_zip, granted_permissions=[])

    removed = manager.uninstall("repo-conventions")
    assert removed.extension_id == "repo-conventions"
    assert not (manager.installed_dir("repo-conventions", "1.0.0")).exists()
    assert manager.list_extensions() == []


async def test_install_requires_exact_permission_consent(
    manager: ExtensionManager, example_extensions: Path, make_extension_zip, tmp_path: Path
) -> None:
    extension_zip = make_extension_zip(example_extensions / "workspace-notes")
    inspection = manager.inspect(extension_zip)
    granted = _permissions(inspection["permissions"])
    with pytest.raises(ConsentError, match="not confirmed"):
        await manager.install(extension_zip, granted_permissions=[])
    with pytest.raises(ConsentError, match="unknown"):
        await manager.install(
            extension_zip,
            granted_permissions=[
                granted[1],
                {"id": "shell.exec", "scope": "workspace"},
            ],
        )
    record = await manager.install(extension_zip, granted_permissions=granted)
    assert record.verified and record.enabled
    assert record.needs_trust is True
    assert record.test_status == "passed"
    assert {p.id for p in record.manifest.permissions} == {"fs.read", "fs.write"}
    assert record.tests["passed"] == 3


async def test_unverified_extension_requires_override(
    store, manager: ExtensionManager, example_extensions: Path, make_extension_zip, tmp_path: Path
) -> None:
    def remove_tests(root: Path) -> None:
        manifest = root / "manifest.yaml"
        text = manifest.read_text(encoding="utf-8")
        text = text.replace("tests:\n  - tests/skill.json\n", "tests: []\n")
        manifest.write_text(text, encoding="utf-8")

    extension_zip = make_extension_zip(example_extensions / "repo-conventions", "no-tests.zip", edit=remove_tests)
    record = await manager.install(extension_zip, granted_permissions=[])
    assert record.test_status == "unverified"
    assert not record.enabled
    with pytest.raises(ExtensionNotVerifiedError, match="unverified"):
        manager.enable("repo-conventions", "1.0.0")
    record = manager.enable("repo-conventions", "1.0.0", allow_unverified=True)
    assert record.enabled and record.status == "unverified"


async def test_tamper_detection_disables_extension(
    manager: ExtensionManager, example_extensions: Path, make_extension_zip
) -> None:
    extension_zip = make_extension_zip(example_extensions / "repo-conventions")
    await manager.install(extension_zip, granted_permissions=[])
    skill = manager.installed_dir("repo-conventions", "1.0.0") / "SKILL.md"
    skill.write_text(skill.read_text(encoding="utf-8") + "\ntampered\n", encoding="utf-8")
    with pytest.raises(ExtensionTamperedError):
        manager.enable("repo-conventions", "1.0.0")
    assert manager.get_extension("repo-conventions", "1.0.0").enabled is False
    with pytest.raises(ExtensionTamperedError):
        manager.verify_installed(manager.get_extension("repo-conventions", "1.0.0"))


async def test_upgrade_and_rollback(manager: ExtensionManager, example_extensions: Path, make_extension_zip, tmp_path: Path) -> None:
    v1 = make_extension_zip(example_extensions / "repo-conventions", "v1.zip")
    await manager.install(v1, granted_permissions=[])

    def bump_version(root: Path) -> None:
        manifest = root / "manifest.yaml"
        manifest.write_text(
            manifest.read_text(encoding="utf-8").replace("version: 1.0.0", "version: 1.1.0"),
            encoding="utf-8",
        )

    v11 = make_extension_zip(example_extensions / "repo-conventions", "v11.zip", edit=bump_version)
    record = await manager.install(v11, granted_permissions=[])
    assert record.version == "1.1.0" and record.enabled
    assert manager.get_extension("repo-conventions", "1.0.0").enabled is False
    rolled = manager.rollback("repo-conventions")
    assert rolled.version == "1.0.0" and rolled.enabled
    assert manager.get_extension("repo-conventions", "1.1.0").enabled is False
    versions = sorted(r.version for r in manager.list_extensions())
    assert versions == ["1.0.0", "1.1.0"]


async def test_rollback_skips_failed_candidate_and_restores_older_version(
    store, manager: ExtensionManager, example_extensions: Path, make_extension_zip
) -> None:
    def with_version(version: str):
        def edit(root: Path) -> None:
            manifest = root / "manifest.yaml"
            manifest.write_text(
                manifest.read_text(encoding="utf-8").replace(
                    "version: 1.0.0", f"version: {version}"
                ),
                encoding="utf-8",
            )

        return edit

    for version in ("1.0.0", "1.1.0"):
        archive = make_extension_zip(
            example_extensions / "repo-conventions",
            f"repo-{version}.zip",
            edit=with_version(version),
        )
        await manager.install(archive, granted_permissions=[])
    store.execute(
        "UPDATE extensions SET test_status='failed' WHERE extension_id=? AND version=?",
        ("repo-conventions", "1.1.0"),
    )
    archive = make_extension_zip(
        example_extensions / "repo-conventions",
        "repo-1.2.0.zip",
        edit=with_version("1.2.0"),
    )
    await manager.install(archive, granted_permissions=[])
    rolled = manager.rollback("repo-conventions")
    assert rolled.version == "1.0.0" and rolled.enabled
    assert manager.get_extension("repo-conventions", "1.2.0").enabled is False


async def test_failed_tests_are_recorded_and_blocked(
    manager: ExtensionManager, example_extensions: Path, make_extension_zip
) -> None:
    def break_test(root: Path) -> None:
        test_file = root / "tests" / "skill.json"
        spec = json.loads(test_file.read_text(encoding="utf-8"))
        spec["expect_skill_contains"] = "THIS STRING IS NOT PRESENT"
        test_file.write_text(json.dumps(spec), encoding="utf-8")

    extension_zip = make_extension_zip(example_extensions / "repo-conventions", "failing.zip", edit=break_test)
    record = await manager.install(extension_zip, granted_permissions=[])
    assert record.test_status == "failed" and not record.enabled
    assert record.tests["failed"] == 1
    with pytest.raises(ExtensionNotVerifiedError, match="failed its package tests"):
        manager.enable("repo-conventions", "1.0.0", allow_unverified=True)
