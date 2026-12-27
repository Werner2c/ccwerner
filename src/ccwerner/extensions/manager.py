from __future__ import annotations

import os
import shutil
import sys
import tempfile
import uuid
from pathlib import Path, PurePosixPath
from typing import Any

from ccwerner.core.storage import Store, utcnow
from ccwerner.extensions.archive import (
    content_digest,
    extract_and_inspect,
    find_bytecode_caches,
    iter_extension_files,
)
from ccwerner.extensions.defaults import ensure_default_skills_sync
from ccwerner.extensions.errors import (
    ConsentError,
    DependencyError,
    ExtensionError,
    ExtensionNotFoundError,
    ExtensionNotVerifiedError,
    ExtensionTamperedError,
    VersionExistsError,
)
from ccwerner.extensions.manifest import ExtensionType, validate_relative_path
from ccwerner.extensions.models import ExtensionRecord
from ccwerner.extensions.skill_import import (
    MAX_SKILL_FILE_BYTES,
    inspect_skill_zip,
    install_skill_zip,
    parse_skill_frontmatter,
)
from ccwerner.extensions.testrunner import run_extension_tests


class ExtensionManager:
    def __init__(
        self,
        store: Store,
        data_dir: Path,
        workspace: Path,
    *,
    python_executable: str | None = None,
    seed_defaults: bool = True,
    ):
        self.store = store
        self.data_dir = Path(data_dir)
        self.workspace = Path(workspace).resolve()
        self.extensions_root = self.data_dir / "extensions"
        self.staging_root = self.data_dir / "staging"
        legacy_root = self.data_dir / "packs"
        if legacy_root.is_dir():
            if not self.extensions_root.exists():
                os.replace(legacy_root, self.extensions_root)
            else:
                for child in legacy_root.iterdir():
                    target = self.extensions_root / child.name
                    if not target.exists():
                        shutil.move(str(child), str(target))
                shutil.rmtree(legacy_root, ignore_errors=True)
        self.extensions_root.mkdir(parents=True, exist_ok=True)
        self.staging_root.mkdir(parents=True, exist_ok=True)
        self.python_executable = python_executable or sys.executable
        if seed_defaults:
            ensure_default_skills_sync(self)

    # ---- paths & lookup ---------------------------------------------------

    def installed_dir(self, extension_id: str, version: str) -> Path:
        return self.extensions_root / extension_id / version

    def list_extensions(self) -> list[ExtensionRecord]:
        rows = self.store.fetchall("SELECT * FROM extensions ORDER BY extension_id, installed_at DESC")
        return [ExtensionRecord.from_row(row) for row in rows]

    def get_extension(self, extension_id: str, version: str | None = None) -> ExtensionRecord:
        if version is not None:
            row = self.store.fetchone(
                "SELECT * FROM extensions WHERE extension_id=? AND version=?", (extension_id, version)
            )
        else:
            row = self.store.fetchone(
                "SELECT * FROM extensions WHERE extension_id=? AND enabled=1 LIMIT 1", (extension_id,)
            )
            if row is None:
                row = self.store.fetchone(
                    "SELECT * FROM extensions WHERE extension_id=? ORDER BY installed_at DESC, version DESC LIMIT 1",
                    (extension_id,),
                )
        if row is None:
            raise ExtensionNotFoundError(f"Extension not installed: {extension_id}@{version or '*'}")
        return ExtensionRecord.from_row(row)

    def list_enabled(self) -> list[ExtensionRecord]:
        rows = self.store.fetchall("SELECT * FROM extensions WHERE enabled=1 ORDER BY extension_id")
        return [ExtensionRecord.from_row(row) for row in rows]

    def list_skills(self) -> list[dict[str, Any]]:
        """Return local skills and skills supplied by plugins for the Skills UI."""
        grouped: dict[str, list[ExtensionRecord]] = {}
        for record in self.list_extensions():
            if record.manifest.skill:
                grouped.setdefault(record.extension_id, []).append(record)
        result = []
        for versions in grouped.values():
            record = next((item for item in versions if item.enabled), versions[0])
            name = record.name
            description = record.description
            try:
                skill_path = self.installed_dir(record.extension_id, record.version) / Path(
                    *PurePosixPath(record.manifest.skill).parts
                )
                text = skill_path.read_text(encoding="utf-8")
                frontmatter_name, frontmatter_description = parse_skill_frontmatter(text)
                if record.type is ExtensionType.plugin and frontmatter_name:
                    name = frontmatter_name
                if frontmatter_description:
                    description = frontmatter_description
            except (OSError, UnicodeError):
                pass
            source = "local" if record.type is ExtensionType.skill else "plugin"
            result.append(
                {
                    "id": record.extension_id,
                    "name": name,
                    "description": description,
                    "source": source,
                    "plugin_id": record.extension_id if source == "plugin" else None,
                    "plugin_name": record.name if source == "plugin" else None,
                    "plugin_enabled": record.enabled,
                    "editable": record.type is ExtensionType.skill,
                    "extension": record.to_dict(details=False),
                }
            )
        return sorted(result, key=lambda item: item["name"].lower())

    # ---- inspect ----------------------------------------------------------

    def inspect(self, zip_path: str | Path) -> dict[str, Any]:
        with tempfile.TemporaryDirectory(prefix="inspect-", dir=self.staging_root) as tmp:
            extracted = extract_and_inspect(Path(zip_path), Path(tmp))
            return extracted.to_inspection()

    def inspect_skill(self, zip_path: str | Path) -> dict[str, Any]:
        return inspect_skill_zip(zip_path)

    async def install_skill(self, zip_path: str | Path) -> list[ExtensionRecord]:
        return await install_skill_zip(self, zip_path)

    # ---- skill files -------------------------------------------------------

    @staticmethod
    def _skill_file_visible(record: ExtensionRecord, rel: str) -> bool:
        parts = PurePosixPath(rel).parts
        if not parts:
            return False
        if rel in {"manifest.yaml", "checksums.txt"}:
            return False
        if parts[0] == ".ccwerner":
            return False
        if rel in set(record.manifest.tests):
            return False
        if record.type is ExtensionType.plugin and parts[0] in {"tools", "tests"}:
            return False
        return True

    def _skill_package_dir(self, record: ExtensionRecord) -> Path:
        if not record.manifest.skill:
            raise ExtensionError(f"{record.extension_id} does not provide a skill")
        package_dir = self.installed_dir(record.extension_id, record.version)
        self._check_integrity(record, package_dir)
        return package_dir

    def list_skill_files(self, extension_id: str, version: str | None = None) -> list[dict[str, Any]]:
        record = self.get_extension(extension_id, version)
        package_dir = self._skill_package_dir(record)
        editable = record.type is ExtensionType.skill
        result = []
        for rel in iter_extension_files(package_dir):
            if not self._skill_file_visible(record, rel):
                continue
            target = package_dir / Path(*PurePosixPath(rel).parts)
            result.append(
                {
                    "path": rel,
                    "name": target.name,
                    "size": target.stat().st_size,
                    "editable": editable,
                }
            )
        return result

    def read_skill_file(
        self, extension_id: str, version: str | None, path: str
    ) -> dict[str, Any]:
        record = self.get_extension(extension_id, version)
        try:
            rel = validate_relative_path(path)
        except ValueError as exc:
            raise ExtensionError(str(exc)) from exc
        package_dir = self._skill_package_dir(record)
        if not self._skill_file_visible(record, rel):
            raise ExtensionError("Internal extension files are not exposed in the skill editor")
        target = package_dir / Path(*PurePosixPath(rel).parts)
        if not target.is_file() or target.stat().st_size > MAX_SKILL_FILE_BYTES:
            raise ExtensionError("Skill file is missing or too large for the text editor")
        data = target.read_bytes()
        if b"\x00" in data:
            raise ExtensionError("Binary skill resources cannot be opened as text")
        try:
            content = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ExtensionError("Skill file is not valid UTF-8") from exc
        return {
            "path": rel,
            "content": content,
            "size": len(data),
            "editable": record.type is ExtensionType.skill,
        }

    def write_skill_file(
        self, extension_id: str, version: str | None, path: str, content: str
    ) -> ExtensionRecord:
        record = self.get_extension(extension_id, version)
        if record.type is not ExtensionType.skill:
            raise ExtensionError("Skills provided by plugins are read-only")
        try:
            rel = validate_relative_path(path)
        except ValueError as exc:
            raise ExtensionError(str(exc)) from exc
        package_dir = self._skill_package_dir(record)
        if not self._skill_file_visible(record, rel):
            raise ExtensionError("Internal extension files cannot be edited")
        target = package_dir / Path(*PurePosixPath(rel).parts)
        if not target.is_file():
            raise ExtensionError("The skill editor only supports editing existing files")
        data = content.encode("utf-8")
        if len(data) > MAX_SKILL_FILE_BYTES:
            raise ExtensionError("Skill file is too large (limit 1 MiB)")
        target.write_bytes(data)
        digest = content_digest(package_dir)
        with self.store.connect() as conn:
            conn.execute(
                "UPDATE extensions SET content_sha256=? WHERE extension_id=? AND version=?",
                (digest, record.extension_id, record.version),
            )
        return self.get_extension(record.extension_id, record.version)

    # ---- install ----------------------------------------------------------

    async def install(
        self,
        zip_path: str | Path,
        *,
        granted_permissions: list[dict[str, str]] | None = None,
        auto_enable: bool = True,
        allow_unverified: bool = False,
    ) -> ExtensionRecord:
        staging_dir = self.staging_root / f"install-{uuid.uuid4().hex}"
        moved = False
        try:
            extracted = extract_and_inspect(Path(zip_path), staging_dir)
            manifest = extracted.manifest
            final_dir = self.installed_dir(manifest.id, manifest.version)
            existing = self.store.fetchone(
                "SELECT 1 AS x FROM extensions WHERE extension_id=? AND version=?",
                (manifest.id, manifest.version),
            )
            if existing or final_dir.exists():
                raise VersionExistsError(
                    f"{manifest.id}@{manifest.version} is already installed; bump the version"
                )
            self._check_consent(manifest.permissions, granted_permissions or [])
            if extracted.dependency_issues:
                raise DependencyError(
                    "Missing or unsatisfied Python dependencies: "
                    + "; ".join(extracted.dependency_issues)
                )
            report = await run_extension_tests(
                staging_dir, manifest, python_executable=self.python_executable
            )
            test_status = str(report.get("status") or "failed")
            final_dir.parent.mkdir(parents=True, exist_ok=True)
            os.replace(staging_dir, final_dir)
            moved = True
            with self.store.connect() as conn:
                conn.execute(
                    "INSERT INTO extensions(extension_id, version, name, description, type, archive_sha256, "
                    "content_sha256, installed_at, test_status, tests_json, manifest_json, "
                    "install_consent, enabled) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        manifest.id,
                        manifest.version,
                        manifest.name,
                        manifest.description,
                        manifest.type.value,
                        extracted.archive_sha256,
                        extracted.content_sha256,
                        utcnow(),
                        test_status,
                        Store.dumps(report),
                        Store.dumps(manifest.model_dump(mode="json")),
                        1,
                        0,
                    ),
                )
            record = self.get_extension(manifest.id, manifest.version)
            can_enable = test_status == "passed" or (
                test_status == "unverified" and allow_unverified
            )
            if auto_enable and can_enable:
                record = self.enable(
                    manifest.id, manifest.version, allow_unverified=allow_unverified
                )
            return record
        finally:
            if not moved and staging_dir.exists():
                shutil.rmtree(staging_dir, ignore_errors=True)

    async def rerun_tests(self, extension_id: str, version: str | None = None) -> ExtensionRecord:
        record = self.get_extension(extension_id, version)
        package_dir = self.installed_dir(record.extension_id, record.version)
        self._check_integrity(record, package_dir)
        report = await run_extension_tests(
            package_dir, record.manifest, python_executable=self.python_executable
        )
        status = str(report.get("status") or "failed")
        with self.store.connect() as conn:
            conn.execute(
                "UPDATE extensions SET test_status=?, tests_json=? WHERE extension_id=? AND version=?",
                (status, Store.dumps(report), record.extension_id, record.version),
            )
            if status == "failed":
                conn.execute(
                    "UPDATE extensions SET enabled=0 WHERE extension_id=? AND version=?",
                    (record.extension_id, record.version),
                )
        return self.get_extension(record.extension_id, record.version)

    @staticmethod
    def _check_consent(permissions: list[Any], granted: list[dict[str, str]]) -> None:
        declared = {(p.id, p.scope) for p in permissions}
        granted_set = set()
        for item in granted:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                raise ConsentError("granted_permissions must contain {id, scope} objects")
            scope = item.get("scope")
            if not isinstance(scope, str):
                raise ConsentError("granted_permissions entries require a string scope")
            granted_set.add((item["id"], scope))
        if declared != granted_set:
            missing = sorted(declared - granted_set)
            extra = sorted(granted_set - declared)
            parts = []
            if missing:
                parts.append("not confirmed: " + ", ".join(f"{pid} ({scope})" for pid, scope in missing))
            if extra:
                parts.append("unknown permissions: " + ", ".join(f"{pid} ({scope})" for pid, scope in extra))
            raise ConsentError(
                "Install consent must exactly match the declared permissions ("
                + "; ".join(parts)
                + ")"
            )

    # ---- lifecycle --------------------------------------------------------

    def _set_enabled(self, extension_id: str, version: str, enabled: bool) -> None:
        with self.store.connect() as conn:
            if enabled:
                conn.execute("UPDATE extensions SET enabled=0 WHERE extension_id=?", (extension_id,))
                conn.execute(
                    "UPDATE extensions SET enabled=1 WHERE extension_id=? AND version=?",
                    (extension_id, version),
                )
                last = conn.execute(
                    "SELECT version FROM extension_enable_history WHERE extension_id=? ORDER BY id DESC LIMIT 1",
                    (extension_id,),
                ).fetchone()
                if last is None or last["version"] != version:
                    conn.execute(
                        "INSERT INTO extension_enable_history(extension_id, version, enabled_at) VALUES(?,?,?)",
                        (extension_id, version, utcnow()),
                    )
            else:
                conn.execute(
                    "UPDATE extensions SET enabled=0 WHERE extension_id=? AND version=?",
                    (extension_id, version),
                )

    def enable(
        self, extension_id: str, version: str | None = None, *, allow_unverified: bool = False
    ) -> ExtensionRecord:
        record = self.get_extension(extension_id, version)
        if not record.install_consent:
            raise ConsentError(f"{record.extension_id}@{record.version} has no recorded install consent")
        package_dir = self.installed_dir(record.extension_id, record.version)
        try:
            self._check_integrity(record, package_dir)
        except ExtensionTamperedError:
            self._set_enabled(record.extension_id, record.version, False)
            raise
        if record.test_status == "failed":
            raise ExtensionNotVerifiedError(
                f"{record.extension_id}@{record.version} failed its package tests; fix the extension and "
                "install a new version"
            )
        if record.test_status != "passed" and not allow_unverified:
            raise ExtensionNotVerifiedError(
                f"{record.extension_id}@{record.version} is unverified (no passing tests). "
                "Re-run tests or explicitly allow unverified extensions."
            )
        self._set_enabled(record.extension_id, record.version, True)
        return self.get_extension(record.extension_id, record.version)

    def disable(self, extension_id: str, version: str | None = None) -> ExtensionRecord:
        record = self.get_extension(extension_id, version)
        self._set_enabled(record.extension_id, record.version, False)
        return self.get_extension(record.extension_id, record.version)

    def rollback(self, extension_id: str) -> ExtensionRecord:
        current = self.store.fetchone(
            "SELECT version FROM extensions WHERE extension_id=? AND enabled=1 LIMIT 1", (extension_id,)
        )
        if current is None:
            raise ExtensionError(f"No enabled version of {extension_id} to roll back from")
        history = self.store.fetchall(
            "SELECT version FROM extension_enable_history WHERE extension_id=? ORDER BY id DESC",
            (extension_id,),
        )
        last_error: ExtensionError | None = None
        for row in history:
            candidate = row["version"]
            if candidate == current["version"]:
                continue
            exists = self.store.fetchone(
                "SELECT test_status FROM extensions WHERE extension_id=? AND version=?",
                (extension_id, candidate),
            )
            if exists is None:
                continue
            try:
                return self.enable(
                    extension_id,
                    candidate,
                    allow_unverified=exists["test_status"] == "unverified",
                )
            except ExtensionError as exc:
                # A newer rollback candidate may have failed tests or been
                # tampered with since it was enabled. Try older known-good ones.
                last_error = exc
                continue
        if last_error is not None:
            raise ExtensionError(
                f"No previously enabled version of {extension_id} can be restored"
            ) from last_error
        raise ExtensionError(f"No previously enabled version of {extension_id} is still installed")

    def uninstall(self, extension_id: str, version: str | None = None) -> ExtensionRecord:
        record = self.get_extension(extension_id, version)
        self._set_enabled(record.extension_id, record.version, False)
        package_dir = self.installed_dir(record.extension_id, record.version)
        if package_dir.exists():
            try:
                shutil.rmtree(package_dir)
            except OSError as exc:
                raise ExtensionError(f"Could not remove installed files: {exc}") from exc
        with self.store.connect() as conn:
            conn.execute(
                "DELETE FROM extensions WHERE extension_id=? AND version=?",
                (record.extension_id, record.version),
            )
            conn.execute(
                "DELETE FROM extension_enable_history WHERE extension_id=? AND version=?",
                (record.extension_id, record.version),
            )
            conn.execute(
                "DELETE FROM extension_grants WHERE extension_id=? AND version=?",
                (record.extension_id, record.version),
            )
        return record

    # ---- integrity --------------------------------------------------------

    def _check_integrity(self, record: ExtensionRecord, package_dir: Path) -> None:
        if not package_dir.is_dir():
            raise ExtensionTamperedError(
                f"Installed files are missing for {record.extension_id}@{record.version}"
            )
        cache_files = find_bytecode_caches(package_dir)
        if cache_files:
            raise ExtensionTamperedError(
                f"{record.extension_id}@{record.version} contains an unexpected Python cache: "
                f"{cache_files[0]}"
            )
        actual = content_digest(package_dir)
        if actual != record.content_sha256:
            raise ExtensionTamperedError(
                f"{record.extension_id}@{record.version} files changed after install; refusing to load"
            )

    def verify_installed(self, record: ExtensionRecord) -> None:
        self._check_integrity(record, self.installed_dir(record.extension_id, record.version))

    # ---- grants -----------------------------------------------------------

    def list_grants(self) -> list[dict[str, Any]]:
        workspace = os.path.normcase(str(self.workspace))
        return self.store.list_grants(workspace)

    def revoke_grant(self, extension_id: str, version: str, permission: str, scope: str) -> bool:
        workspace = os.path.normcase(str(self.workspace))
        return self.store.revoke_grant(workspace, extension_id, version, permission, scope)
