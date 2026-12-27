from __future__ import annotations

import asyncio
import logging
import tempfile
import threading
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ccwerner.extensions.skill_import import install_skill_zip

if TYPE_CHECKING:
    from ccwerner.extensions.manager import ExtensionManager

log = logging.getLogger(__name__)

DEFAULT_SKILLS_SEED_SETTING = "default_skills_seed_version"
DEFAULT_SKILLS_SEED_VERSION = "2"
DEFAULT_SKILLS_ROOT = Path(__file__).resolve().parent.parent / "default_skills"

# The archive name controls the visible skill name; the folder and frontmatter
# keep AstrBot's hyphenated convention.
DEFAULT_SKILLS: tuple[dict[str, str], ...] = (
    {
        "id": "plugin-create",
        "resource": "plugin-create",
        "archive": "plugin_create.zip",
    },
    {
        "id": "skill-create",
        "resource": "skill-create",
        "archive": "skill_create.zip",
    },
)


def _build_archive(resource_dir: Path, archive_path: Path) -> None:
    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(resource_dir.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            relative = path.relative_to(resource_dir).as_posix()
            archive.write(path, f"{resource_dir.name}/{relative}")


async def ensure_default_skills(manager: ExtensionManager) -> list[str]:
    """Install missing built-in skills once per seed version."""
    if manager.store.get_setting(DEFAULT_SKILLS_SEED_SETTING) == DEFAULT_SKILLS_SEED_VERSION:
        return []
    installed: list[str] = []
    complete = True
    existing_ids = {record.extension_id for record in manager.list_extensions()}
    for spec in DEFAULT_SKILLS:
        if spec["id"] in existing_ids:
            continue
        resource_dir = DEFAULT_SKILLS_ROOT / spec["resource"]
        if not resource_dir.is_dir():
            log.warning("Default skill resource is missing: %s", resource_dir)
            complete = False
            continue
        try:
            with tempfile.TemporaryDirectory(
                prefix="default-skill-", dir=manager.staging_root
            ) as temp:
                archive_path = Path(temp) / spec["archive"]
                _build_archive(resource_dir, archive_path)
                records = await install_skill_zip(manager, archive_path)
                installed.extend(record.extension_id for record in records)
                existing_ids.update(record.extension_id for record in records)
        except Exception as exc:  # noqa: BLE001 - keep app startup usable
            log.warning("Could not install default skill %s: %s", spec["id"], exc)
            complete = False
    if complete:
        manager.store.set_setting(DEFAULT_SKILLS_SEED_SETTING, DEFAULT_SKILLS_SEED_VERSION)
    return installed


def _run_sync(coroutine: Any) -> Any:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coroutine)
    outcome: dict[str, Any] = {}

    def runner() -> None:
        try:
            outcome["value"] = asyncio.run(coroutine)
        except BaseException as exc:  # noqa: BLE001 - re-raised on the caller thread
            outcome["error"] = exc

    thread = threading.Thread(target=runner, name="ccwerner-default-skills", daemon=True)
    thread.start()
    thread.join()
    if "error" in outcome:
        raise outcome["error"]
    return outcome.get("value")


def ensure_default_skills_sync(manager: ExtensionManager) -> list[str]:
    return _run_sync(ensure_default_skills(manager))
