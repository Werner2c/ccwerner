from __future__ import annotations

import sqlite3
import zipfile
from pathlib import Path

import pytest

from ccwerner.core.skills import SkillRegistry
from ccwerner.core.storage import Store
from ccwerner.extensions.errors import ExtensionError
from ccwerner.extensions.manager import ExtensionManager
from ccwerner.extensions.manifest import ExtensionType


def _write_skill_zip(root: Path, filename: str, files: dict[str, str]) -> Path:
    path = root / filename
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return path


def _skill_md(name: str, description: str = "Test skill instructions") -> str:
    return f"---\nname: {name}\ndescription: {description}\n---\n\n# {name}\n\nFollow these instructions.\n"


async def test_install_raw_skill_zip_and_edit_files(
    manager: ExtensionManager, tmp_path: Path
) -> None:
    zip_path = _write_skill_zip(
        tmp_path,
        "My-Raw-Skill.zip",
        {
            "wrapper/SKILL.md": _skill_md(
                "image_gen", "Generate images with the ModelScope API."
            ),
            "wrapper/resources/api.md": "# API notes\n",
            "wrapper/config.json": '{"token": ""}\n',
        },
    )

    preview = manager.inspect_skill(zip_path)
    assert preview["skills"][0]["id"] == "my-raw-skill"
    assert preview["skills"][0]["name"] == "My-Raw-Skill"
    assert preview["skills"][0]["description"] == "Generate images with the ModelScope API."
    assert preview["skills"][0]["file_count"] == 3

    records = await manager.install_skill(zip_path)
    assert len(records) == 1
    record = records[0]
    assert record.extension_id == "my-raw-skill"
    assert record.name == "My-Raw-Skill"
    assert record.type is ExtensionType.skill
    assert record.enabled and record.status == "verified"
    assert manager.installed_dir(record.extension_id, record.version).is_dir()

    files = manager.list_skill_files(record.extension_id, record.version)
    paths = [item["path"] for item in files]
    assert "SKILL.md" in paths
    assert "resources/api.md" in paths
    assert "manifest.yaml" not in paths
    assert ".ccwerner/skill-test.json" not in paths

    read = manager.read_skill_file(record.extension_id, record.version, "SKILL.md")
    assert read["editable"] is True
    assert "Generate images" in read["content"]

    edited = manager.write_skill_file(
        record.extension_id,
        record.version,
        "resources/api.md",
        "# Updated API notes\n",
    )
    assert edited.content_sha256 != record.content_sha256
    manager.verify_installed(manager.get_extension(record.extension_id, record.version))
    assert (
        manager.read_skill_file(record.extension_id, record.version, "resources/api.md")["content"]
        == "# Updated API notes\n"
    )

    skills = manager.list_skills()
    assert len(skills) == 1
    assert skills[0]["source"] == "local"
    assert skills[0]["editable"] is True
    assert skills[0]["name"] == "My-Raw-Skill"

    with pytest.raises(ExtensionError):
        manager.write_skill_file(record.extension_id, record.version, "../outside.md", "x")


async def test_raw_skill_upload_updates_existing_local_skill(
    manager: ExtensionManager, tmp_path: Path
) -> None:
    zip_path = _write_skill_zip(
        tmp_path,
        "repeatable.zip",
        {"repeatable/SKILL.md": _skill_md("repeatable")},
    )
    first = (await manager.install_skill(zip_path))[0]
    second = (await manager.install_skill(zip_path))[0]
    assert first.extension_id == second.extension_id == "repeatable"
    assert second.version == "1.0.1"
    assert [record.version for record in manager.list_extensions()] == ["1.0.1"]
    assert manager.get_extension("repeatable").enabled


async def test_raw_skill_zip_can_contain_multiple_skills(
    manager: ExtensionManager, tmp_path: Path
) -> None:
    zip_path = _write_skill_zip(
        tmp_path,
        "multi.zip",
        {
            "alpha/SKILL.md": _skill_md("alpha", "First skill"),
            "beta/SKILL.md": _skill_md("beta", "Second skill"),
        },
    )
    preview = manager.inspect_skill(zip_path)
    assert [item["id"] for item in preview["skills"]] == ["alpha", "beta"]
    records = await manager.install_skill(zip_path)
    assert {record.extension_id for record in records} == {"alpha", "beta"}
    assert {record.status for record in records} == {"verified"}


async def test_raw_skill_rejects_invalid_zips(
    manager: ExtensionManager, tmp_path: Path
) -> None:
    no_skill = _write_skill_zip(
        tmp_path, "no-skill.zip", {"wrapper/README.md": "# no skill here\n"}
    )
    with pytest.raises(ExtensionError, match="No SKILL.md"):
        manager.inspect_skill(no_skill)

    bad_frontmatter = _write_skill_zip(
        tmp_path, "bad-frontmatter.zip", {"bad/SKILL.md": "# missing frontmatter\n"}
    )
    with pytest.raises(ExtensionError, match="frontmatter"):
        manager.inspect_skill(bad_frontmatter)

    manifest_zip = _write_skill_zip(
        tmp_path,
        "old-manifest.zip",
        {"manifest.yaml": "type: bundle\n", "SKILL.md": _skill_md("old")},
    )
    with pytest.raises(ExtensionError, match="old manifest layout"):
        manager.inspect_skill(manifest_zip)


async def test_plugin_provided_skill_is_visible_and_read_only(
    manager: ExtensionManager, example_extensions: Path, make_extension_zip, tmp_path: Path
) -> None:
    plugin_zip = make_extension_zip(example_extensions / "workspace-notes")
    inspection = manager.inspect(plugin_zip)
    grants = [{"id": p["id"], "scope": p["scope"]} for p in inspection["permissions"]]
    plugin = await manager.install(plugin_zip, granted_permissions=grants)
    assert plugin.type is ExtensionType.plugin
    assert plugin.manifest.skill == "SKILL.md"

    skills = manager.list_skills()
    assert len(skills) == 1
    skill = skills[0]
    assert skill["id"] == "workspace-notes"
    assert skill["source"] == "plugin"
    assert skill["plugin_id"] == "workspace-notes"
    assert skill["plugin_enabled"] is True
    assert skill["editable"] is False

    files = manager.list_skill_files("workspace-notes", plugin.version)
    paths = [item["path"] for item in files]
    assert "SKILL.md" in paths
    assert "tools/notes.py" not in paths
    assert "tests/outline.json" not in paths
    assert "manifest.yaml" not in paths

    read = manager.read_skill_file("workspace-notes", plugin.version, "SKILL.md")
    assert read["editable"] is False
    with pytest.raises(ExtensionError, match="read-only"):
        manager.write_skill_file("workspace-notes", plugin.version, "SKILL.md", "changed")

    collision = _write_skill_zip(
        tmp_path,
        "workspace-notes.zip",
        {"workspace-notes/SKILL.md": _skill_md("workspace-notes")},
    )
    with pytest.raises(ExtensionError, match="already used by an installed plugin"):
        await manager.install_skill(collision)


async def test_install_skill_zip_via_sidecar_shape(
    manager: ExtensionManager, tmp_path: Path
) -> None:
    zip_path = _write_skill_zip(
        tmp_path, "sidecar-skill.zip", {"sidecar-skill/SKILL.md": _skill_md("sidecar-skill")}
    )
    installed = await manager.install_skill(zip_path)
    assert installed[0].to_dict()["has_skill"] is True


async def test_legacy_schema_is_migrated_to_extensions(
    manager: ExtensionManager, example_extensions: Path, make_extension_zip
) -> None:
    plugin_zip = make_extension_zip(example_extensions / "workspace-notes")
    inspection = manager.inspect(plugin_zip)
    grants = [{"id": p["id"], "scope": p["scope"]} for p in inspection["permissions"]]
    record = await manager.install(plugin_zip, granted_permissions=grants)
    assert record.type is ExtensionType.plugin

    data_dir = manager.data_dir
    database = data_dir / "app.sqlite"
    with sqlite3.connect(database) as connection:
        connection.execute("ALTER TABLE extensions RENAME TO packs")
        connection.execute(
            "ALTER TABLE extension_enable_history RENAME TO pack_enable_history"
        )
        connection.execute("ALTER TABLE extension_grants RENAME TO pack_grants")
        for table in ("packs", "pack_enable_history", "pack_grants"):
            connection.execute(f"ALTER TABLE {table} RENAME COLUMN extension_id TO pack_id")
        connection.execute("ALTER TABLE audit RENAME COLUMN extension_id TO pack_id")
        connection.execute("ALTER TABLE audit RENAME COLUMN extension_version TO pack_version")
        connection.execute("UPDATE packs SET type='bundle'")
        manifest = connection.execute("SELECT manifest_json FROM packs").fetchone()[0]
        connection.execute(
            "UPDATE packs SET manifest_json=?",
            (manifest.replace('"type":"plugin"', '"type":"bundle"'),),
        )
        connection.commit()

    old_root = data_dir / "extensions"
    legacy_root = data_dir / "packs"
    old_root.rename(legacy_root)

    store = Store(data_dir)
    migrated = ExtensionManager(store, data_dir, manager.workspace, seed_defaults=False)
    record = migrated.get_extension("workspace-notes")
    assert record.type is ExtensionType.plugin
    assert record.manifest.skill == "SKILL.md"
    assert record.manifest.type is ExtensionType.plugin
    assert (migrated.extensions_root / "workspace-notes" / record.version).is_dir()
    assert not legacy_root.exists()
    assert migrated.list_skills()[0]["source"] == "plugin"


def test_default_skill_is_seeded_once_and_stays_editable(
    store: Store, tmp_path: Path, workspace: Path
) -> None:
    manager = ExtensionManager(store, tmp_path / "data", workspace)
    records = manager.list_extensions()
    assert [record.extension_id for record in records] == ["plugin-create", "skill-create"]
    record = next(item for item in records if item.extension_id == "skill-create")
    assert record.type is ExtensionType.skill
    assert record.enabled is True
    assert record.name == "skill_create"
    assert record.version == "1.0.0"

    skills = manager.list_skills()
    assert [(item["id"], item["name"], item["source"]) for item in skills] == [
        ("plugin-create", "plugin_create", "local"),
        ("skill-create", "skill_create", "local")
    ]
    files = {item["path"] for item in manager.list_skill_files("skill-create")}
    assert {"SKILL.md", "scripts/init_skill.py", "scripts/validate_skill.py"} <= files
    skill_md = manager.read_skill_file("skill-create", None, "SKILL.md")
    assert "Create CCWerner Skills" in skill_md["content"]
    plugin_files = {item["path"] for item in manager.list_skill_files("plugin-create")}
    assert {"SKILL.md", "scripts/init_plugin.py"} <= plugin_files
    plugin_md = manager.read_skill_file("plugin-create", None, "SKILL.md")
    assert "Create CCWerner Plugins" in plugin_md["content"]
    registry = SkillRegistry(manager)
    for reference in ("skill-create", "skill_create", "skill-creator", "skill_creator"):
        loaded = registry.load(reference)
        assert loaded["id"] == "skill-create"
        assert Path(loaded["directory"]) == manager.installed_dir(
            "skill-create", record.version
        )
        assert "Create CCWerner Skills" in loaded["content"]
    with pytest.raises(ExtensionError) as missing:
        registry.load("missing-skill")
    assert "Available enabled skills" in str(missing.value)
    assert "skill-create" in str(missing.value)

    manager.uninstall("skill-create", record.version)
    second = ExtensionManager(store, tmp_path / "data", workspace)
    assert [item.extension_id for item in second.list_extensions()] == ["plugin-create"]
