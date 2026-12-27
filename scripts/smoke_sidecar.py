"""Smoke-test a CCWerner sidecar (frozen exe or python -m ccwerner.sidecar).

Usage:
  python scripts/smoke_sidecar.py --exe apps/desktop/src-tauri/binaries/ccwerner-sidecar-x86_64-pc-windows-msvc.exe
  python scripts/smoke_sidecar.py --source
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ZIP = ROOT / "examples" / "dist" / "workspace-notes-1.0.0.ccwplugin.zip"
SKILL_ZIP = ROOT / "examples" / "dist" / "repo-conventions.zip"


class Client:
    def __init__(self, command: list[str]):
        self.process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        self._id = 0
        self.events: list[dict] = []

    def request(self, method: str, params: dict | None = None) -> object:
        assert self.process.stdin and self.process.stdout
        self._id += 1
        request_id = self._id
        self.process.stdin.write(json.dumps({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}}) + "\n")
        self.process.stdin.flush()
        while True:
            line = self.process.stdout.readline()
            if not line:
                self.process.wait(timeout=10)
                raise RuntimeError(f"sidecar closed stdout. stderr:\n{self.process.stderr.read() if self.process.stderr else ''}")
            message = json.loads(line)
            if message.get("method") == "event":
                self.events.append(message.get("params") or {})
                continue
            if message.get("id") == request_id:
                if "error" in message:
                    raise RuntimeError(message["error"].get("message") or "RPC error")
                return message.get("result")

    def close(self) -> tuple[int, str]:
        assert self.process.stdin and self.process.stderr
        self.process.stdin.close()
        try:
            code = self.process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self.process.kill()
            code = self.process.wait(timeout=10)
        stderr = self.process.stderr.read()
        return code, stderr


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--exe", type=Path)
    parser.add_argument("--source", action="store_true")
    args = parser.parse_args()
    if not args.exe and not args.source:
        parser.error("pass --exe PATH or --source")
    if not PLUGIN_ZIP.is_file():
        parser.error(f"Example plugin missing: {PLUGIN_ZIP}")
    if not SKILL_ZIP.is_file():
        parser.error(f"Example skill missing: {SKILL_ZIP}")
    with tempfile.TemporaryDirectory(prefix="ccwerner-smoke-") as tmp:
        data = Path(tmp) / "data"
        workspace = Path(tmp) / "workspace"
        workspace.mkdir()
        if args.exe:
            command = [str(args.exe.resolve()), "--data-dir", str(data), "--workspace", str(workspace)]
        else:
            command = [sys.executable, "-m", "ccwerner.sidecar", "--data-dir", str(data), "--workspace", str(workspace)]
        client = Client(command)
        try:
            hello = client.request("system.hello")
            print("hello:", hello["version"], hello["workspace"])
            default_skills = client.request("extensions.list_skills")
            for skill_id, skill_name in (
                ("skill-create", "skill_create"),
                ("plugin-create", "plugin_create"),
            ):
                default_skill = next(
                    (item for item in default_skills if item["id"] == skill_id),
                    None,
                )
                if (
                    default_skill is None
                    or default_skill["name"] != skill_name
                    or default_skill["source"] != "local"
                    or not default_skill["extension"]["enabled"]
                ):
                    raise AssertionError(f"default skill was not seeded: {default_skill}")
                print("default skill:", default_skill["name"], default_skill["id"])
            inspection = client.request("extensions.inspect", {"path": str(PLUGIN_ZIP)})
            grant = [
                {"id": p["id"], "scope": p["scope"]}
                for p in inspection["permissions"]
            ]
            installed = client.request(
                "extensions.install",
                {
                    "path": str(PLUGIN_ZIP),
                    "granted_permissions": grant,
                    "auto_enable": True,
                },
            )
            print("installed:", installed["id"], installed["version"], installed["status"], installed["enabled"])
            if installed["status"] != "verified" or not installed["enabled"]:
                raise AssertionError(f"unexpected install state: {installed}")
            detail = client.request("extensions.get", {"extension_id": "workspace-notes"})
            if detail["tests"].get("passed") != 3:
                raise AssertionError(f"unexpected test report: {detail['tests']}")
            skills = client.request("extensions.list_skills")
            plugin_skill = next(item for item in skills if item["id"] == "workspace-notes")
            if plugin_skill["source"] != "plugin" or plugin_skill["editable"]:
                raise AssertionError(f"unexpected plugin skill view: {plugin_skill}")
            disabled = client.request("extensions.disable", {"extension_id": "workspace-notes"})
            if disabled["enabled"]:
                raise AssertionError("plugin should be disabled")
            removed = client.request("extensions.uninstall", {"extension_id": "workspace-notes"})
            print("uninstalled:", removed["id"], removed["version"])

            preview = client.request("extensions.inspect_skill", {"path": str(SKILL_ZIP)})
            print("skill preview:", [item["id"] for item in preview["skills"]])
            installed_skill = client.request(
                "extensions.install_skill", {"path": str(SKILL_ZIP)}
            )["installed"][0]
            print(
                "installed skill:",
                installed_skill["id"],
                installed_skill["version"],
                installed_skill["status"],
                installed_skill["enabled"],
            )
            if installed_skill["id"] != "repo-conventions" or not installed_skill["enabled"]:
                raise AssertionError(f"unexpected skill install state: {installed_skill}")
            files = client.request(
                "extensions.skill_files",
                {
                    "extension_id": "repo-conventions",
                    "version": installed_skill["version"],
                },
            )
            paths = [item["path"] for item in files]
            if "SKILL.md" not in paths or "manifest.yaml" in paths:
                raise AssertionError(f"unexpected skill files: {paths}")
            edited = client.request(
                "extensions.write_skill_file",
                {
                    "extension_id": "repo-conventions",
                    "version": installed_skill["version"],
                    "path": "resources/checklist.md",
                    "content": "# Updated checklist\n",
                },
            )
            if edited["content_sha256"] == installed_skill["content_sha256"]:
                raise AssertionError("editing a skill file did not update its content digest")
            removed_skill = client.request(
                "extensions.uninstall", {"extension_id": "repo-conventions"}
            )
            print("uninstalled skill:", removed_skill["id"], removed_skill["version"])
            print("events:", sorted({e.get("type") for e in client.events}))
        finally:
            code, stderr = client.close()
        if code != 0:
            print(stderr, file=sys.stderr)
            raise SystemExit(f"sidecar exited with {code}")
        print("sidecar smoke test passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
