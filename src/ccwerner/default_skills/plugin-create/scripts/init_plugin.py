"""Create a minimal CCWerner plugin source directory with tests."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

PLUGIN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,63}$")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plugin_id", help="Lowercase hyphenated plugin id.")
    parser.add_argument(
        "--path",
        required=True,
        type=Path,
        help="Parent directory that will contain the plugin source folder.",
    )
    parser.add_argument("--description", required=True, help="One-sentence plugin description.")
    parser.add_argument(
        "--with-skill",
        action="store_true",
        help="Include a read-only bundled SKILL.md and its structural test.",
    )
    args = parser.parse_args()

    if not PLUGIN_ID_RE.fullmatch(args.plugin_id):
        parser.error("plugin_id must be 2-64 lowercase letters, digits, or hyphens")
    description = args.description.strip()
    if not description:
        parser.error("description must not be empty")

    source = args.path.expanduser().resolve(strict=False) / args.plugin_id
    if source.exists():
        parser.error(f"target already exists: {source}")
    (source / "tools").mkdir(parents=True)
    (source / "tests").mkdir()

    tool_source = """\"\"\"Minimal plugin tool. Replace this example with the real behavior.\"\"\"

from __future__ import annotations

from typing import Any


def echo_text(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    del ctx
    return {"text": str(args.get("text", ""))}
"""
    (source / "tools" / "example.py").write_text(tool_source, encoding="utf-8")

    tests = ["tests/example.json"]
    manifest_lines = [
        "schema_version: 1",
        f"id: {args.plugin_id}",
        f"name: {json.dumps(args.plugin_id.replace('-', ' ').title())}",
        "version: 0.1.0",
        f"description: {json.dumps(description, ensure_ascii=False)}",
        "type: plugin",
        "",
        "compat:",
        '  ccwerner: ">=0.1.0"',
        "",
        "permissions: []",
        "",
        "tools:",
        "  - name: echo_text",
        "    description: Return the provided text as JSON.",
        "    entrypoint: tools/example.py:echo_text",
        "    parameters:",
        "      type: object",
        "      properties:",
        "        text:",
        "          type: string",
        "      required: [text]",
        "      additionalProperties: false",
    ]
    if args.with_skill:
        manifest_lines += ["", "skill: SKILL.md"]
        tests.append("tests/skill.json")
        (source / "SKILL.md").write_text(
            "---\n"
            f"name: {args.plugin_id}\n"
            "description: Use this plugin when the user asks to echo text or check the bundled example tool.\n"
            "---\n\n"
            "# Example Plugin Skill\n\n"
            "Use `echo_text` to return the provided text. Remove this example guidance and describe the real workflow.\n",
            encoding="utf-8",
        )
        (source / "tests" / "skill.json").write_text(
            json.dumps(
                {
                    "name": "bundled skill is present",
                    "kind": "skill",
                    "expect_files": ["SKILL.md"],
                    "expect_skill_contains": "echo_text",
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    manifest_lines += ["", "tests:"] + [f"  - {item}" for item in tests]
    (source / "manifest.yaml").write_text("\n".join(manifest_lines) + "\n", encoding="utf-8")

    (source / "tests" / "example.json").write_text(
        json.dumps(
            {
                "name": "echo_text returns the provided text",
                "tool": "echo_text",
                "arguments": {"text": "hello"},
                "expect": {"contains": "hello"},
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(source)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
