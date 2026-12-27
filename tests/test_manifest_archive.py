from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from ccwerner.extensions.archive import extract_and_inspect, safe_extract
from ccwerner.extensions.errors import ArchiveError, ManifestError
from ccwerner.extensions.manifest import ExtensionManifest, load_manifest_text, normalize_origin


def test_manifest_parsing_and_types(example_extensions: Path) -> None:
    manifest = load_manifest_text((example_extensions / "workspace-notes" / "manifest.yaml").read_text())
    assert isinstance(manifest, ExtensionManifest)
    assert manifest.type.value == "plugin"
    assert manifest.permissions[0].risk == "low"
    assert manifest.permissions[1].risk == "medium"
    assert manifest.tools[0].name == "outline_note"


def test_manifest_rejects_bad_network_scope() -> None:
    text = """
schema_version: 1
id: bad-scope
name: Bad Scope
version: 1.0.0
type: plugin
tools:
  - name: fetch
    description: Fetch one URL
    entrypoint: tools/fetch.py:run
permissions:
  - id: net.http
    scope: https://example.com/path
    reason: Call an API
"""
    with pytest.raises(ManifestError):
        load_manifest_text(text)


def test_skill_manifest_rejects_permissions_and_dependencies() -> None:
    base = """
schema_version: 1
id: pure-skill
name: Pure Skill
version: 1.0.0
type: skill
skill: SKILL.md
"""
    for extra in (
        "permissions:\n  - id: fs.read\n    scope: workspace\n    reason: Read files\n",
        "dependencies:\n  python:\n    - requests>=2\n",
    ):
        with pytest.raises(ManifestError):
            load_manifest_text(base + extra)


def test_origin_normalization_keeps_ipv6_brackets() -> None:
    assert normalize_origin("HTTP://[::1]:8188") == "http://[::1]:8188"
    assert normalize_origin("https://[2001:db8::1]") == "https://[2001:db8::1]"


def test_manifest_rejects_missing_tools_for_plugin() -> None:
    text = """
schema_version: 1
id: empty-plugin
name: Empty Plugin
version: 1.0.0
type: plugin
"""
    with pytest.raises(ManifestError, match="at least one tool"):
        load_manifest_text(text)


def test_manifest_rejects_namespaced_tool_name_over_64_chars() -> None:
    tool_name = "a" * 60
    text = f"""
schema_version: 1
id: long-plugin
name: Long Plugin
version: 1.0.0
type: plugin
tools:
  - name: {tool_name}
    description: Tool
    entrypoint: tools/x.py:run
"""
    with pytest.raises(ManifestError, match="too long"):
        load_manifest_text(text)


def test_safe_extract_rejects_zip_slip(tmp_path: Path) -> None:
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("../evil.txt", "nope")
    with pytest.raises(ArchiveError, match="Unsafe"):
        safe_extract(bad, tmp_path / "out")


def test_safe_extract_rejects_absolute_path(tmp_path: Path) -> None:
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("/absolute.txt", "nope")
    with pytest.raises(ArchiveError):
        safe_extract(bad, tmp_path / "out")


def test_safe_extract_rejects_duplicate_casefold_paths(tmp_path: Path) -> None:
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("Readme.md", "a")
        zf.writestr("README.md", "b")
    with pytest.raises(ArchiveError, match="Duplicate"):
        safe_extract(bad, tmp_path / "out")


@pytest.mark.parametrize("name", ["pkg/__pycache__/x.cpython-313.pyc", "pkg/x.pyc", "x.pyo"])
def test_safe_extract_rejects_python_bytecode_caches(tmp_path: Path, name: str) -> None:
    bad = tmp_path / "cache.zip"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr(name, b"cache")
    with pytest.raises(ArchiveError, match="bytecode"):
        safe_extract(bad, tmp_path / "out")


def test_checksum_and_dependency_checks(
    example_extensions: Path, make_extension_zip, tmp_path: Path
) -> None:
    extension_zip = make_extension_zip(example_extensions / "workspace-notes")
    extracted = extract_and_inspect(extension_zip, tmp_path / "extract")
    assert extracted.checksums_verified
    assert extracted.dependencies_ok
    assert extracted.manifest.id == "workspace-notes"


def test_checksum_mismatch_rejected(
    example_extensions: Path, make_extension_zip, tmp_path: Path
) -> None:
    def tamper_zip(root: Path) -> None:
        readme = root / "SKILL.md"
        readme.write_text(readme.read_text() + "\nchanged after checksums\n", encoding="utf-8")

    # Build normally, then rebuild the zip after modifying the file while keeping the old checksums.
    good = make_extension_zip(example_extensions / "workspace-notes", "good.zip")
    with zipfile.ZipFile(good) as zf:
        zf.extractall(tmp_path / "srccopy")
    root = tmp_path / "srccopy"
    tamper_zip(root)
    bad = tmp_path / "bad-checksums.zip"
    with zipfile.ZipFile(bad, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(p for p in root.rglob("*") if p.is_file()):
            zf.write(path, path.relative_to(root).as_posix())
    with pytest.raises(ArchiveError, match="Checksum mismatch"):
        extract_and_inspect(bad, tmp_path / "extract-bad")
