from __future__ import annotations

import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

from ccwerner.extensions.archive import (
    build_extension_archive,
    safe_extract,
)
from ccwerner.extensions.errors import ExtensionError
from ccwerner.extensions.manifest import ExtensionManifest, ExtensionType, load_manifest_text

MAX_SKILL_MD_BYTES = 512 * 1024
MAX_SKILL_FILE_BYTES = 1024 * 1024
SKILL_TEST_PATH = ".ccwerner/skill-test.json"
IGNORED_TOP_PARTS = {"__MACOSX"}
IGNORED_NAMES = {".DS_Store", "Thumbs.db"}


@dataclass(frozen=True)
class SkillCandidate:
    id: str
    name: str
    description: str
    root: Path
    files: tuple[str, ...]
    skill_file: str


def _ignored(rel: str) -> bool:
    parts = PurePosixPath(rel).parts
    if not parts:
        return True
    if parts[0] in IGNORED_TOP_PARTS:
        return True
    return any(part in IGNORED_NAMES for part in parts)


def _normalise_name(value: str) -> str:
    return re.sub(r"\s+", "_", value.strip())[:80]


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")[:64].strip("-")
    if not slug:
        raise ExtensionError("Skill has no usable name for an extension id")
    if len(slug) < 2:
        slug = f"skill-{slug}"
    return slug


def _parse_skill_markdown(path: Path) -> tuple[str, str]:
    if not path.is_file():
        raise ExtensionError("SKILL.md is missing")
    if path.stat().st_size > MAX_SKILL_MD_BYTES:
        raise ExtensionError("SKILL.md is too large (limit 512 KiB)")
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ExtensionError(f"SKILL.md must be valid UTF-8: {exc}") from exc
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ExtensionError("SKILL.md must begin with YAML frontmatter")
    try:
        end = next(index for index, line in enumerate(lines[1:], start=1) if line.strip() == "---")
    except StopIteration as exc:
        raise ExtensionError("SKILL.md YAML frontmatter is not closed") from exc
    try:
        metadata = yaml.safe_load("\n".join(lines[1:end])) or {}
    except yaml.YAMLError as exc:
        raise ExtensionError(f"SKILL.md has invalid YAML frontmatter: {exc}") from exc
    if not isinstance(metadata, dict):
        raise ExtensionError("SKILL.md frontmatter must be a YAML mapping")
    name = metadata.get("name")
    description = metadata.get("description")
    if name is not None and not isinstance(name, str):
        raise ExtensionError("SKILL.md frontmatter name must be a string")
    if not isinstance(description, str) or not description.strip():
        raise ExtensionError("SKILL.md frontmatter description must be a non-empty string")
    body = "\n".join(lines[end + 1 :]).strip()
    if not body:
        raise ExtensionError("SKILL.md body must not be empty")
    return (_normalise_name(name) if isinstance(name, str) and name.strip() else ""), description.strip()


def parse_skill_frontmatter(text: str) -> tuple[str, str]:
    """Leniently read name/description for display; invalid data yields empties."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return "", ""
    try:
        end = next(index for index, line in enumerate(lines[1:], start=1) if line.strip() == "---")
        metadata = yaml.safe_load("\n".join(lines[1:end])) or {}
    except (StopIteration, yaml.YAMLError):
        return "", ""
    if not isinstance(metadata, dict):
        return "", ""
    name = metadata.get("name")
    description = metadata.get("description")
    return (
        name.strip() if isinstance(name, str) else "",
        description.strip() if isinstance(description, str) else "",
    )


def _skill_files(root: Path) -> tuple[list[str], str]:
    files = sorted(
        rel
        for rel in (
            path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()
        )
        if not _ignored(rel)
    )
    skill_md = "SKILL.md" if "SKILL.md" in files else "skill.md"
    if skill_md not in files:
        raise ExtensionError("SKILL.md is missing at the skill directory root")
    return files, skill_md


def extract_skill_candidates(zip_path: str | Path, dest: Path) -> tuple[list[SkillCandidate], str]:
    zip_path = Path(zip_path)
    dest = Path(dest)
    archive_sha, raw_files = safe_extract(zip_path, dest)
    files = [rel for rel in raw_files if not _ignored(rel)]
    if not files:
        raise ExtensionError("Skill zip is empty")
    root = dest
    if "manifest.yaml" in files:
        raise ExtensionError(
            "This zip uses the old manifest layout. Upload a plugin on the Plugins page "
            "or upload an AstrBot-style SKILL.md zip on the Skills page."
        )

    roots: list[tuple[Path, str]] = []
    if "SKILL.md" in files or "skill.md" in files:
        roots.append((root, _normalise_name(zip_path.stem)))
    else:
        top_dirs = sorted(
            {PurePosixPath(rel).parts[0] for rel in files if len(PurePosixPath(rel).parts) > 1}
        )
        for dirname in top_dirs:
            candidate_root = root / dirname
            if (candidate_root / "SKILL.md").is_file() or (candidate_root / "skill.md").is_file():
                roots.append((candidate_root, _normalise_name(dirname)))
        if len(roots) == 1:
            roots[0] = (roots[0][0], _normalise_name(zip_path.stem))

    if not roots:
        raise ExtensionError(
            "No SKILL.md found. The zip must contain SKILL.md at its root or in a top-level skill folder."
        )

    candidates: list[SkillCandidate] = []
    seen_ids: set[str] = set()
    for candidate_root, display_name in roots:
        if (candidate_root / "manifest.yaml").exists():
            raise ExtensionError(
                "A skill folder must not contain a CCWerner manifest.yaml; upload the raw skill zip instead."
            )
        candidate_files, skill_md = _skill_files(candidate_root)
        _frontmatter_name, description = _parse_skill_markdown(candidate_root / skill_md)
        slug = _slugify(display_name)
        if slug in seen_ids:
            raise ExtensionError(f"Multiple skills in this zip resolve to the same id: {slug}")
        seen_ids.add(slug)
        candidates.append(
            SkillCandidate(
                id=slug,
                name=display_name,
                description=description,
                root=candidate_root,
                files=tuple(candidate_files),
                skill_file=skill_md,
            )
        )
    return candidates, archive_sha


def inspect_skill_zip(zip_path: str | Path) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="skill-inspect-") as temp:
        candidates, archive_sha = extract_skill_candidates(zip_path, Path(temp))
        return {
            "archive_sha256": archive_sha,
            "skills": [
                {
                    "id": candidate.id,
                    "name": candidate.name,
                    "description": candidate.description,
                    "file_count": len(candidate.files),
                }
                for candidate in candidates
            ],
        }


def _copy_skill_tree(candidate: SkillCandidate, destination: Path) -> None:
    for rel in candidate.files:
        source = candidate.root / Path(*PurePosixPath(rel).parts)
        target_rel = "SKILL.md" if rel == candidate.skill_file else rel
        target = destination / Path(*PurePosixPath(target_rel).parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)


def build_skill_extension_archive(
    candidate: SkillCandidate,
    version: str,
    work_root: Path,
) -> tuple[Path, ExtensionManifest]:
    source_dir = work_root / f"src-{candidate.id}"
    if source_dir.exists():
        shutil.rmtree(source_dir)
    source_dir.mkdir(parents=True)
    _copy_skill_tree(candidate, source_dir)

    test_path = source_dir / Path(*PurePosixPath(SKILL_TEST_PATH).parts)
    test_path.parent.mkdir(parents=True, exist_ok=True)
    test_path.write_text(
        '{"name":"SKILL.md is present","kind":"skill","expect_files":["SKILL.md"]}\n',
        encoding="utf-8",
    )
    manifest_data = {
        "schema_version": 1,
        "id": candidate.id,
        "name": candidate.name,
        "version": version,
        "description": candidate.description[:500],
        "type": "skill",
        "skill": "SKILL.md",
        "tests": [SKILL_TEST_PATH],
    }
    (source_dir / "manifest.yaml").write_text(
        yaml.safe_dump(manifest_data, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    manifest = load_manifest_text((source_dir / "manifest.yaml").read_text(encoding="utf-8"))
    archive_path = work_root / f"{candidate.id}-{version}.zip"
    build_extension_archive(source_dir, archive_path)
    return archive_path, manifest


def _next_skill_version(existing_versions: list[str]) -> str:
    if not existing_versions:
        return "1.0.0"
    patches = []
    for value in existing_versions:
        match = re.fullmatch(r"1\.0\.(\d+)(?:[-+].+)?", value)
        if match:
            patches.append(int(match.group(1)))
    return f"1.0.{(max(patches) + 1) if patches else len(existing_versions)}"


async def install_skill_zip(manager: Any, zip_path: str | Path) -> list[Any]:
    with tempfile.TemporaryDirectory(prefix="skill-install-", dir=manager.staging_root) as temp:
        work_root = Path(temp)
        candidates, _archive_sha = extract_skill_candidates(zip_path, work_root / "extracted")
        installed: list[Any] = []
        for candidate in candidates:
            existing = [
                record
                for record in manager.list_extensions()
                if record.extension_id == candidate.id
            ]
            if any(record.type is not ExtensionType.skill for record in existing):
                raise ExtensionError(
                    f"Skill id '{candidate.id}' is already used by an installed plugin"
                )
            version = _next_skill_version([record.version for record in existing])
            archive_path, _manifest = build_skill_extension_archive(
                candidate, version, work_root / "build"
            )
            record = await manager.install(
                archive_path,
                granted_permissions=[],
                auto_enable=True,
                allow_unverified=False,
            )
            for previous in existing:
                try:
                    manager.uninstall(previous.extension_id, previous.version)
                except ExtensionError:
                    pass
            installed.append(record)
        return installed
