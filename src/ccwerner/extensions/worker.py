"""Plugin worker process.

This module is the child process entrypoint and is intentionally independent from
LangChain and host-side modules. It speaks newline-delimited JSON on stdin/stdout.
"""

from __future__ import annotations

import contextlib
import importlib
import json
import sys
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from ccwerner.extensions.errors import CapabilityError
from ccwerner.extensions.manifest import ExtensionManifest, load_manifest_text

_protocol_in = sys.stdin
_protocol_out = sys.stdout
_host_request_seq = 0


def _send(message: dict[str, Any]) -> None:
    _protocol_out.write(json.dumps(message, ensure_ascii=True, separators=(",", ":")) + "\n")
    _protocol_out.flush()


def _log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


class PluginContext:
    """Host capabilities exposed to a plugin tool.

    A plugin only receives these methods; direct OS access by plugin code is not
    prevented by this class (see docs/security-model.md).
    """

    def __init__(self) -> None:
        self._seq = 0

    def _host_call(self, capability: str, arguments: dict[str, Any]) -> Any:
        self._seq += 1
        request_id = f"w-{self._seq}"
        _send(
            {
                "id": request_id,
                "method": "host.call",
                "params": {"capability": capability, "arguments": arguments},
            }
        )
        while True:
            line = _protocol_in.readline()
            if not line:
                raise CapabilityError("Host closed the worker connection")
            try:
                message = json.loads(line)
            except json.JSONDecodeError as exc:
                raise CapabilityError(f"Malformed message from host: {exc}") from exc
            if message.get("id") != request_id or "method" in message:
                # Host requests would mean the host is not sequential; reject loudly
                # rather than silently pairing the wrong response.
                raise CapabilityError("Unexpected message from host while waiting for a capability result")
            if "error" in message:
                error = message.get("error") or {}
                raise CapabilityError(str(error.get("message") or "Capability request failed"))
            return message.get("result")

    def read_text(self, path: str) -> str:
        return str(self._host_call("fs.read", {"path": path}))

    def write_text(self, path: str, content: str) -> dict[str, Any]:
        return self._host_call("fs.write", {"path": path, "content": content})

    def http_request(
        self,
        method: str,
        url: str,
        headers: dict[str, str] | None = None,
        body: str | None = None,
    ) -> dict[str, Any]:
        arguments: dict[str, Any] = {"method": method, "url": url}
        if headers is not None:
            arguments["headers"] = headers
        if body is not None:
            arguments["body"] = body
        return self._host_call("net.http", arguments)

    def run_command(self, command: str, timeout_s: int = 60) -> dict[str, Any]:
        return self._host_call("shell.exec", {"command": command, "timeout_s": timeout_s})

    def comfyui_generate(
        self,
        workflow: dict[str, Any],
        config_id: str,
        *,
        label: str = "",
        timeout_s: int = 600,
    ) -> dict[str, Any]:
        arguments: dict[str, Any] = {
            "workflow": workflow,
            "config_id": config_id,
            "timeout_s": timeout_s,
        }
        if label:
            arguments["label"] = label
        return self._host_call("gpu.comfyui", arguments)

    def comfyui_generate_jobs(
        self,
        workflows: list[dict[str, Any]],
        config_id: str,
        *,
        label: str = "",
        timeout_s: int = 600,
    ) -> dict[str, Any]:
        arguments: dict[str, Any] = {
            "workflows": workflows,
            "config_id": config_id,
            "timeout_s": timeout_s,
        }
        if label:
            arguments["label"] = label
        return self._host_call("gpu.comfyui", arguments)


def _load_entrypoint(manifest: ExtensionManifest, tool_name: str):
    tool = next((t for t in manifest.tools if t.name == tool_name), None)
    if tool is None:
        raise KeyError(f"Unknown tool: {tool_name}")
    module_rel, func_name = tool.entrypoint.split(":", 1)
    module_name = module_rel[:-3].replace("/", ".")
    module = importlib.import_module(module_name)
    func = getattr(module, func_name, None)
    if not callable(func):
        raise AttributeError(f"Tool entrypoint is not callable: {tool.entrypoint}")
    return tool, func


def _validate_arguments(tool, arguments: dict[str, Any]) -> None:
    validator = Draft202012Validator(tool.parameters)
    errors = sorted(validator.iter_errors(arguments), key=lambda e: list(e.path))
    if errors:
        first = errors[0]
        location = ".".join(str(p) for p in first.path) or "arguments"
        raise ValueError(f"Invalid tool arguments at {location}: {first.message}")


def serve(package_dir: Path) -> int:
    manifest_path = package_dir / "manifest.yaml"
    manifest = load_manifest_text(manifest_path.read_text(encoding="utf-8"))
    sys.path.insert(0, str(package_dir))
    context = PluginContext()
    # Anything printed by plugins goes to stderr; stdout is reserved for the protocol.
    sys.stdout = sys.stderr
    for raw in _protocol_in:
        raw = raw.strip()
        if not raw:
            continue
        try:
            message = json.loads(raw)
        except json.JSONDecodeError as exc:
            _log(f"worker: malformed input: {exc}")
            continue
        request_id = message.get("id")
        method = message.get("method")
        if method is None:
            _log("worker: unexpected response message with no pending request")
            continue
        params = message.get("params") or {}
        if method == "shutdown":
            _send({"id": request_id, "result": {"ok": True}})
            return 0
        if method == "ping":
            _send(
                {
                    "id": request_id,
                    "result": {"ok": True, "tools": [t.name for t in manifest.tools]},
                }
            )
            continue
        if method != "call_tool":
            _send({"id": request_id, "error": {"message": f"Unknown method: {method}"}})
            continue
        tool_name = params.get("name")
        arguments = params.get("arguments") or {}
        try:
            tool, func = _load_entrypoint(manifest, str(tool_name))
            if not isinstance(arguments, dict):
                raise ValueError("Tool arguments must be a JSON object")
            _validate_arguments(tool, arguments)
            with contextlib.redirect_stdout(sys.stderr):
                result = func(arguments, context)
            _send({"id": request_id, "result": result})
        except BaseException as exc:  # noqa: BLE001 - report plugin failures to host
            _send(
                {
                    "id": request_id,
                    "error": {"message": str(exc) or type(exc).__name__, "type": type(exc).__name__},
                }
            )
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    if len(argv) != 2:
        _log("usage: python -m ccwerner.extensions.worker <package-dir>")
        return 2
    try:
        return serve(Path(argv[1]).resolve())
    except Exception as exc:  # noqa: BLE001
        _log(f"worker failed to start: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
