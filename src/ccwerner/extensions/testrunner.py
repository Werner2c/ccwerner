from __future__ import annotations

import json
import time
from pathlib import Path, PurePosixPath
from typing import Any

from ccwerner.core.storage import utcnow
from ccwerner.extensions.capabilities import resolve_capability
from ccwerner.extensions.manifest import ExtensionManifest
from ccwerner.extensions.worker_client import WorkerProcess

MOCK_KEY = {
    "fs.read": "read_text",
    "fs.write": "write_text",
    "net.http": "http_request",
    "shell.exec": "run_command",
    "gpu.comfyui": "comfyui_generate_jobs",
}


def _result_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _safe_test_name(data: Any, default: str) -> str:
    if isinstance(data, dict) and isinstance(data.get("name"), str) and data["name"].strip():
        return data["name"].strip()[:120]
    return default


def _run_skill_test(root: Path, manifest: ExtensionManifest, spec: dict[str, Any]) -> None:
    for rel in spec.get("expect_files", []) or []:
        if not isinstance(rel, str):
            raise ValueError("expect_files must contain relative path strings")
        pure = PurePosixPath(rel)
        if pure.is_absolute() or ".." in pure.parts or "\\" in rel:
            raise ValueError(f"Unsafe expect_files path: {rel!r}")
        if not (root / Path(*pure.parts)).is_file():
            raise AssertionError(f"Expected file is missing: {rel}")
    expected_text = spec.get("expect_skill_contains")
    if expected_text is not None:
        if not isinstance(expected_text, str):
            raise ValueError("expect_skill_contains must be a string")
        if not manifest.skill:
            raise AssertionError("Extension has no skill file")
        skill_path = root / Path(*PurePosixPath(manifest.skill).parts)
        text = skill_path.read_text(encoding="utf-8")
        if expected_text not in text:
            raise AssertionError(f"Skill does not contain expected text: {expected_text!r}")


def _check_expectation(actual: Any, expect: dict[str, Any]) -> None:
    if not isinstance(expect, dict):
        raise ValueError("expect must be an object")
    text = _result_text(actual)
    if "equals" in expect and actual != expect["equals"]:
        raise AssertionError(
            f"Result did not equal expected value. Actual: {text[:500]}"
        )
    if "contains" in expect:
        needle = str(expect["contains"])
        if needle not in text:
            raise AssertionError(f"Result does not contain {needle!r}. Actual: {text[:500]}")
    if "not_contains" in expect:
        needle = str(expect["not_contains"])
        if needle in text:
            raise AssertionError(f"Result unexpectedly contains {needle!r}")


async def run_extension_tests(
    package_dir: Path,
    manifest: ExtensionManifest,
    *,
    python_executable: str | None = None,
) -> dict[str, Any]:
    package_dir = Path(package_dir)
    started = utcnow()
    if not manifest.tests:
        return {
            "status": "unverified",
            "passed": 0,
            "failed": 0,
            "total": 0,
            "ran_at": started,
            "results": [],
        }

    results: list[dict[str, Any]] = []
    worker: WorkerProcess | None = None
    current_mocks: dict[str, Any] = {}

    async def host_handler(capability: str, arguments: dict[str, Any]) -> Any:
        # Test capabilities still have to be declared in the manifest. No real
        # workspace, network or shell access is available in tests.
        resolve_capability(manifest, capability, arguments)
        key = MOCK_KEY.get(capability, capability)
        if key not in current_mocks and capability == "gpu.comfyui":
            # Older bridge plugins use the comfyui_generate mock key.
            legacy_key = (
                "comfyui_generate"
                if key == "comfyui_generate_jobs"
                else "comfyui_generate_jobs"
            )
            if legacy_key in current_mocks:
                key = legacy_key
        if key not in current_mocks:
            raise RuntimeError(f"Test does not provide a mock for capability {capability!r}")
        mocked = current_mocks[key]
        # The spec allows {"content": "..."} for read_text, while the real host
        # returns the file text directly.
        if (
            capability == "fs.read"
            and isinstance(mocked, dict)
            and isinstance(mocked.get("content"), str)
        ):
            return mocked["content"]
        return mocked

    plugin_tests: list[tuple[str, dict[str, Any], str]] = []
    for index, rel in enumerate(manifest.tests, 1):
        test_path = package_dir / Path(*PurePosixPath(rel).parts)
        default_name = f"test {index}: {rel}"
        try:
            spec = json.loads(test_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            results.append(
                {
                    "name": default_name,
                    "status": "failed",
                    "error": f"Could not read test spec: {exc}",
                    "duration_ms": 0,
                }
            )
            continue
        if not isinstance(spec, dict):
            results.append(
                {
                    "name": default_name,
                    "status": "failed",
                    "error": "Test spec must be a JSON object",
                    "duration_ms": 0,
                }
            )
            continue
        name = _safe_test_name(spec, default_name)
        if spec.get("kind") == "skill":
            t0 = time.perf_counter()
            try:
                _run_skill_test(package_dir, manifest, spec)
                results.append(
                    {
                        "name": name,
                        "status": "passed",
                        "duration_ms": int((time.perf_counter() - t0) * 1000),
                    }
                )
            except Exception as exc:  # noqa: BLE001 - test failure is data
                results.append(
                    {
                        "name": name,
                        "status": "failed",
                        "error": str(exc) or type(exc).__name__,
                        "duration_ms": int((time.perf_counter() - t0) * 1000),
                    }
                )
            continue
        plugin_tests.append((name, spec, rel))

    if plugin_tests:
        worker = WorkerProcess(package_dir, host_handler, python_executable=python_executable)
        try:
            await worker.start(timeout=20.0)
        except Exception as exc:  # noqa: BLE001
            error = f"Plugin worker could not start: {exc}"
            for name, _spec, _rel in plugin_tests:
                results.append(
                    {"name": name, "status": "failed", "error": error, "duration_ms": 0}
                )
            await worker.close()
            worker = None
            plugin_tests = []

    if worker is not None:
        try:
            for name, spec, _rel in plugin_tests:
                t0 = time.perf_counter()
                try:
                    tool_name = spec.get("tool")
                    if not isinstance(tool_name, str):
                        raise ValueError("Plugin test requires a string 'tool'")
                    if not any(t.name == tool_name for t in manifest.tools):
                        raise ValueError(f"Unknown tool in test: {tool_name!r}")
                    arguments = spec.get("arguments", {})
                    if not isinstance(arguments, dict):
                        raise ValueError("Test arguments must be an object")
                    mocks = spec.get("mocks", {})
                    if not isinstance(mocks, dict):
                        raise ValueError("Test mocks must be an object")
                    current_mocks = mocks
                    actual = await worker.call_tool(tool_name, arguments, timeout=30.0)
                    _check_expectation(actual, spec.get("expect", {}))
                    results.append(
                        {
                            "name": name,
                            "status": "passed",
                            "duration_ms": int((time.perf_counter() - t0) * 1000),
                        }
                    )
                except Exception as exc:  # noqa: BLE001 - test failure is data
                    results.append(
                        {
                            "name": name,
                            "status": "failed",
                            "error": str(exc) or type(exc).__name__,
                            "duration_ms": int((time.perf_counter() - t0) * 1000),
                        }
                    )
                finally:
                    current_mocks = {}
        finally:
            await worker.close()

    passed = sum(1 for r in results if r["status"] == "passed")
    failed = sum(1 for r in results if r["status"] == "failed")
    return {
        "status": "passed" if failed == 0 and passed > 0 else "failed",
        "passed": passed,
        "failed": failed,
        "total": passed + failed,
        "ran_at": started,
        "results": results,
    }
