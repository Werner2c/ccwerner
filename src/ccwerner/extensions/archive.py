from __future__ import annotations

import hashlib
import importlib.metadata
import re
import shutil
import stat
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from packaging.requirements import Requirement

from ccwerner.extensions.errors import ArchiveError, ManifestError
from ccwerner.extensions.manifest import (
    ExtensionManifest,
    load_manifest_text,
    validate_relative_path,
)

MAX_ENTRIES = 500
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_TOTAL_BYTES = 50 * 1024 * 1024
MAX_ARCHIVE_BYTES = 60 * 1024 * 1024
MAX_MANIFEST_BYTES = 256 * 1024

CHECKSUM_LINE_RE = re.compile(r"^([0-9a-fA-F]{64})\s+\*?(.+)$")
IGNORED_DIGEST_PARTS = {"__pycache__"}


@dataclass
class ExtractedExtension:
    root: Path
    manifest: ExtensionManifest
    archive_sha256: str
    content_sha256: str
    files: list[str]
    dependency_issues: list[str] = field(default_factory=list)
    checksums_verified: bool = False

    @property
    def dependencies_ok(self) -> bool:
        return not self.dependency_issues

    def to_inspection(self) -> dict[str, Any]:
        from ccwerner.extensions.manifest import PERMISSION_RISK

        return {
            "manifest": self.manifest.model_dump(mode="json"),
            "permissions": [
                {
                    "id": p.id,
                    "scope": p.scope,
                    "reason": p.reason,
                    "risk": PERMISSION_RISK[p.id],
                }
                for p in self.manifest.permissions
            ],
            "tools": [
                {"name": t.name, "description": t.description} for t in self.manifest.tools
            ],
            "needs_trust": bool(self.manifest.tools),
            "archive_sha256": self.archive_sha256,
            "content_sha256": self.content_sha256,
            "file_count": len(self.files),
            "checksums_verified": self.checksums_verified,
            "dependency_issues": list(self.dependency_issues),
            "dependencies_ok": self.dependencies_ok,
            "has_tests": bool(self.manifest.tests),
        }


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def iter_extension_files(root: Path) -> list[str]:
    files: list[str] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        parts = PurePosixPath(rel).parts
        if any(part in IGNORED_DIGEST_PARTS for part in parts) or path.suffix == ".pyc":
            continue
        files.append(rel)
    return files


def find_bytecode_caches(root: Path) -> list[str]:
    """Return Python cache files that must not exist inside an extension tree."""
    found: list[str] = []
    for path in sorted(Path(root).rglob("*")):
        if not path.is_file():
            continue
        parts = path.relative_to(root).parts
        if "__pycache__" in {part.casefold() for part in parts} or path.suffix.lower() in {
            ".pyc",
            ".pyo",
        }:
            found.append(path.relative_to(root).as_posix())
    return found


def content_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for rel in iter_extension_files(root):
        digest.update(rel.encode("utf-8"))
        digest.update(b"\0")
        digest.update(sha256_file(root / rel).encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


def _normalize_zip_name(info: zipfile.ZipInfo) -> tuple[str, bool]:
    name = info.filename
    if not name or "\x00" in name or "\\" in name:
        raise ArchiveError(f"Unsafe archive entry name: {name!r}")
    is_dir = name.endswith("/")
    stripped = name[:-1] if is_dir else name
    if not stripped:
        raise ArchiveError("Empty archive entry name")
    if stripped.startswith("/") or ":" in stripped.split("/")[0]:
        raise ArchiveError(f"Absolute or drive-qualified entry is not allowed: {name!r}")
    parts = stripped.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ArchiveError(f"Unsafe archive entry path: {name!r}")
    try:
        safe = validate_relative_path(stripped)
    except ValueError as exc:
        raise ArchiveError(str(exc)) from exc
    safe_parts = {part.casefold() for part in PurePosixPath(safe).parts}
    if "__pycache__" in safe_parts or PurePosixPath(safe).suffix.lower() in {".pyc", ".pyo"}:
        raise ArchiveError(f"Python bytecode caches are not allowed in extensions: {safe!r}")
    return safe, is_dir


def safe_extract(zip_path: Path, dest: Path) -> tuple[str, list[str]]:
    """Validate and extract an archive. Returns (archive sha256, file list)."""
    zip_path = Path(zip_path)
    if not zip_path.is_file():
        raise ArchiveError(f"Archive not found: {zip_path}")
    if zip_path.stat().st_size > MAX_ARCHIVE_BYTES:
        raise ArchiveError("Archive is too large")
    archive_sha = sha256_file(zip_path)
    dest.mkdir(parents=True, exist_ok=True)
    seen: set[str] = set()
    files: list[str] = []
    total = 0
    try:
        zf = zipfile.ZipFile(zip_path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise ArchiveError(f"Not a valid zip archive: {exc}") from exc
    with zf:
        infos = zf.infolist()
        if not infos:
            raise ArchiveError("Archive is empty")
        if len(infos) > MAX_ENTRIES:
            raise ArchiveError(f"Archive has too many entries (limit {MAX_ENTRIES})")
        for info in infos:
            safe, is_dir = _normalize_zip_name(info)
            key = safe.casefold()
            if key in seen:
                raise ArchiveError(f"Duplicate archive path: {safe!r}")
            seen.add(key)
            if info.flag_bits & 0x1:
                raise ArchiveError(f"Encrypted entries are not supported: {info.filename!r}")
            unix_mode = (info.external_attr >> 16) & 0xFFFF
            if stat.S_ISLNK(unix_mode) or (unix_mode & 0o170000) == 0o120000:
                raise ArchiveError(f"Symlinks are not allowed: {info.filename!r}")
            target = dest / Path(*PurePosixPath(safe).parts)
            if is_dir:
                target.mkdir(parents=True, exist_ok=True)
                continue
            if info.file_size > MAX_FILE_BYTES:
                raise ArchiveError(f"Archive entry is too large: {safe!r}")
            total += info.file_size
            if total > MAX_TOTAL_BYTES:
                raise ArchiveError("Archive expands beyond the allowed size")
            target.parent.mkdir(parents=True, exist_ok=True)
            written = 0
            try:
                with zf.open(info, "r") as src, target.open("wb") as out:
                    while True:
                        chunk = src.read(1024 * 1024)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > MAX_FILE_BYTES or total - info.file_size + written > MAX_TOTAL_BYTES:
                            raise ArchiveError(f"Archive entry exceeds size limits while extracting: {safe!r}")
                        out.write(chunk)
            except ArchiveError:
                raise
            except (zipfile.BadZipFile, OSError, RuntimeError) as exc:
                raise ArchiveError(f"Failed to extract {safe!r}: {exc}") from exc
            resolved = target.resolve()
            if not resolved.is_relative_to(dest.resolve()):
                raise ArchiveError(f"Archive entry escapes extraction root: {safe!r}")
            files.append(safe)
    if not files:
        raise ArchiveError("Archive contains no files")
    return archive_sha, sorted(files)


def _require_file(root: Path, rel: str, label: str) -> Path:
    path = root / Path(*PurePosixPath(rel).parts)
    if not path.is_file():
        raise ManifestError(f"{label} file is missing: {rel}")
    if not path.resolve().is_relative_to(root.resolve()):
        raise ManifestError(f"{label} path escapes package root: {rel}")
    return path


def check_dependencies(manifest: ExtensionManifest) -> list[str]:
    issues: list[str] = []
    for raw in manifest.dependencies.python:
        req = Requirement(raw)
        try:
            installed = importlib.metadata.version(req.name)
        except importlib.metadata.PackageNotFoundError:
            issues.append(f"{raw} (not installed)")
            continue
        try:
            if req.specifier and not req.specifier.contains(installed, prereleases=True):
                issues.append(f"{raw} (installed {installed} does not satisfy the requirement)")
        except Exception as exc:  # pragma: no cover - defensive
            issues.append(f"{raw} (could not validate installed version {installed}: {exc})")
    return issues


def verify_checksums(root: Path, files: list[str]) -> bool:
    checksum_path = root / "checksums.txt"
    if not checksum_path.is_file():
        return False
    try:
        text = checksum_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ArchiveError(f"checksums.txt is not readable UTF-8: {exc}") from exc
    expected: dict[str, str] = {}
    for line_no, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = CHECKSUM_LINE_RE.match(line)
        if not match:
            raise ArchiveError(f"Malformed checksums.txt line {line_no}")
        digest, rel = match.group(1).lower(), match.group(2).strip()
        try:
            rel = validate_relative_path(rel)
        except ValueError as exc:
            raise ArchiveError(f"Unsafe path in checksums.txt line {line_no}: {exc}") from exc
        if rel in expected:
            raise ArchiveError(f"Duplicate path in checksums.txt: {rel}")
        expected[rel] = digest
    required = {f for f in files if f != "checksums.txt"}
    missing = sorted(required - set(expected))
    extra = sorted(set(expected) - required)
    if missing or extra:
        detail = []
        if missing:
            detail.append(f"missing entries: {', '.join(missing[:5])}")
        if extra:
            detail.append(f"unknown entries: {', '.join(extra[:5])}")
        raise ArchiveError("checksums.txt does not cover exactly the archive files (" + "; ".join(detail) + ")")
    for rel, expected_hash in expected.items():
        path = root / Path(*PurePosixPath(rel).parts)
        actual = sha256_file(path)
        if actual != expected_hash:
            raise ArchiveError(f"Checksum mismatch for {rel}")
    return True


def inspect_extracted(root: Path, archive_sha256: str) -> ExtractedExtension:
    """Validate an extracted extension directory against its manifest."""
    root = Path(root).resolve()
    cache_files = find_bytecode_caches(root)
    if cache_files:
        raise ManifestError(
            f"Python bytecode caches are not allowed in extension directories: {cache_files[0]}"
        )
    manifest_path = root / "manifest.yaml"
    if not manifest_path.is_file():
        raise ManifestError("manifest.yaml is required at the archive root")
    if manifest_path.stat().st_size > MAX_MANIFEST_BYTES:
        raise ManifestError("manifest.yaml is too large")
    try:
        text = manifest_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ManifestError(f"manifest.yaml is not readable UTF-8: {exc}") from exc
    manifest = load_manifest_text(text)
    if not manifest.compatible_with_current():
        raise ManifestError(
            f"Extension requires CCWerner {manifest.compat.ccwerner}, current is {_current_version()}"
        )
    if manifest.skill:
        skill_path = _require_file(root, manifest.skill, "Skill")
        if skill_path.stat().st_size > 512 * 1024:
            raise ManifestError("Skill file is too large (limit 512 KiB)")
    for tool in manifest.tools:
        module_rel, _func = tool.entrypoint.split(":", 1)
        _require_file(root, module_rel, f"Tool {tool.name} entrypoint")
    for test_rel in manifest.tests:
        _require_file(root, test_rel, "Test")
    files = iter_extension_files(root)
    checksums_verified = verify_checksums(root, files)
    dependency_issues = check_dependencies(manifest)
    return ExtractedExtension(
        root=root,
        manifest=manifest,
        archive_sha256=archive_sha256,
        content_sha256=content_digest(root),
        files=files,
        dependency_issues=dependency_issues,
        checksums_verified=checksums_verified,
    )


def extract_and_inspect(zip_path: Path, dest: Path) -> ExtractedExtension:
    if dest.exists() and any(dest.iterdir()):
        raise ArchiveError(f"Extraction directory is not empty: {dest}")
    archive_sha, _files = safe_extract(zip_path, dest)
    return inspect_extracted(dest, archive_sha)


def copy_extension_tree(source: Path, dest: Path) -> None:
    """Copy an installed extension tree while keeping content identical."""
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(
        source,
        dest,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
    )


def build_extension_archive(source_dir: Path, output_zip: Path) -> Path:
    """Build a plugin archive .zip from a source directory without mutating it.

    checksums.txt is generated in a temporary copy and covers every other file.
    """
    source_dir = Path(source_dir).resolve()
    if not (source_dir / "manifest.yaml").is_file():
        raise ManifestError("Source directory has no manifest.yaml")
    output_zip = Path(output_zip).resolve()
    output_zip.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ccwerner-build-") as tmp:
        staged = Path(tmp) / "extension"
        shutil.copytree(
            source_dir,
            staged,
            ignore=shutil.ignore_patterns("checksums.txt", "__pycache__", "*.pyc", "*.pyo"),
        )
        files = iter_extension_files(staged)
        lines = [f"{sha256_file(staged / Path(*PurePosixPath(rel).parts))}  {rel}" for rel in files]
        (staged / "checksums.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
        inspect_extracted(staged, "")
        with zipfile.ZipFile(output_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for rel in iter_extension_files(staged):
                zf.write(staged / Path(*PurePosixPath(rel).parts), rel)
    return output_zip


def _current_version() -> str:
    from ccwerner import __version__

    return __version__
