from __future__ import annotations

import hashlib
import shutil
import zipfile
from collections.abc import Callable
from pathlib import Path

import pytest

from ccwerner.core.storage import Store
from ccwerner.extensions.manager import ExtensionManager

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_EXTENSION_SOURCES = REPO_ROOT / "examples" / "sources"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()


def _zip_source(source: Path, dest: Path) -> Path:
    files = sorted(
        p for p in source.rglob("*") if p.is_file() and p.relative_to(source).as_posix() != "checksums.txt"
    )
    checks = [f"{_sha256(p)}  {p.relative_to(source).as_posix()}" for p in files]
    (source / "checksums.txt").write_text("\n".join(checks) + "\n", encoding="utf-8")
    dest.parent.mkdir(parents=True, exist_ok=True)
    all_files = sorted(p for p in source.rglob("*") if p.is_file())
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in all_files:
            zf.write(path, path.relative_to(source).as_posix())
    return dest


@pytest.fixture
def make_extension_zip(tmp_path: Path) -> Callable[[Path, str, Callable[[Path], None] | None], Path]:
    counter = {"n": 0}

    def build(
        source: Path, filename: str = "extension.zip", edit: Callable[[Path], None] | None = None
    ) -> Path:
        counter["n"] += 1
        staging = tmp_path / "build" / f"extension-{counter['n']}"
        if staging.exists():
            shutil.rmtree(staging)
        shutil.copytree(source, staging)
        if edit is not None:
            edit(staging)
        return _zip_source(staging, tmp_path / "dist" / filename)

    return build


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    path = tmp_path / "workspace"
    path.mkdir()
    return path


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "data")


@pytest.fixture
def manager(store: Store, tmp_path: Path, workspace: Path) -> ExtensionManager:
    return ExtensionManager(store, tmp_path / "data", workspace, seed_defaults=False)


@pytest.fixture
def example_extensions() -> Path:
    return EXAMPLE_EXTENSION_SOURCES
