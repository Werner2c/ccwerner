---
name: plugin-create
description: Create, revise, test, and package CCWerner Plugins. Use when the user asks to build a plugin, add tools or permissions to a plugin, write a plugin manifest, or package a plugin as a .ccwplugin.zip.
---

# Create CCWerner Plugins

Build a small, verifiable CCWerner Plugin. A Plugin is Python tool code plus a `manifest.yaml`; it may also carry one read-only `SKILL.md` for the agent.

## Know the boundaries

- There are only Skills and Plugins. A local Skill is an AstrBot-style raw `SKILL.md` zip edited on the Skills page. A Plugin is this `manifest.yaml` archive and is managed on the Plugins page.
- Plugin code runs in a separate worker process. Host capabilities must go through `ctx`; the worker is not an OS sandbox. Request only the permissions the plugin genuinely needs.
- A Plugin's bundled Skill is read-only on the Skills page. To change it, rebuild and reinstall the Plugin.
- Do not add a `type: bundle` manifest. Use `type: plugin`.
- A Plugin with no tests is installed as unverified and cannot be enabled by default. Always include tests.

## Source layout

Create the source under `plugins/<plugin-id>/` in the workspace unless the user gives another location:

```text
plugins/my-plugin/
├── manifest.yaml
├── tools/
│   └── my_tool.py
├── tests/
│   ├── my_tool.json
│   └── skill.json          # only when the plugin carries a Skill
├── SKILL.md               # optional
└── references/            # optional Skill resources
```

Do not write README or installation documents instead of a manifest and tests.

## Manifest checklist

Use `schema_version: 1`, `type: plugin`, a lowercase hyphenated `id` (2–64 chars), a semantic `version`, a description, and:

```yaml
compat:
  ccwerner: ">=0.1.0"

permissions:
  - id: fs.read
    scope: workspace
    reason: Read the file the user selects.

tools:
  - name: example_tool
    description: One sentence describing what the tool does.
    entrypoint: tools/example.py:example_tool
    parameters:
      type: object
      properties:
        text:
          type: string
      required: [text]
      additionalProperties: false

skill: SKILL.md             # omit when there is no bundled Skill
tests:
  - tests/example.json
  - tests/skill.json        # when carrying a Skill
```

Available permission ids:

| id | scope | use when |
| --- | --- | --- |
| `fs.read` | `workspace` | reading a workspace file through the broker |
| `fs.write` | `workspace` | writing a workspace file through the broker |
| `net.http` | exact normalized origin, for example `https://api.example.com` | HTTP calls through the broker |
| `shell.exec` | `workspace` | running a command through the broker (high risk, asks every time unless workspace-granted) |
| `gpu.comfyui` | `workspace` | host-managed local ComfyUI workflow and GPU switching |

Version bump rules: edits that are backwards compatible use a patch version; new tools or parameters use a minor version; breaking changes use a major version. Never edit files in the installed data directory directly.

## Tool contract

Each entrypoint is a synchronous function:

```python
from ccwerner.extensions.worker import PluginContext

def example_tool(args: dict, ctx: PluginContext) -> dict:
    return {"text": args["text"].upper()}
```

Return JSON-serializable data. Use `ctx.read_text(path)`, `ctx.write_text(path, content)`, `ctx.http_request(method, url, headers=..., body=...)`, `ctx.run_command(command, timeout_s=...)`, or the GPU methods below only after declaring and justifying the matching permission.

For a batch, call `ctx.comfyui_generate_jobs(workflows, config_id, label=..., timeout_s=...)` once with one workflow dict per requested image; the host handles model switching and ComfyUI's FIFO queue. `config_id` is a compatibility/logging label (a workflow name is fine), not a config-directory lookup. `ctx.comfyui_generate(workflow, config_id, ...)` is the legacy single-workflow API kept for older packages; do not use it in new multi-image plugins. A plugin can read its own bundled files relative to `Path(__file__).resolve().parent.parent`.

## Tests

Write one JSON test per tool behavior in `tests/`:

```json
{
  "name": "example_tool uppercases text",
  "tool": "example_tool",
  "arguments": {"text": "hello"},
  "mocks": {"read_text": {"content": "sample"}},
  "expect": {"contains": "HELLO"}
}
```

Mock keys are `read_text`, `write_text`, `http_request`, `run_command`, and `comfyui_generate_jobs` (`comfyui_generate` is a legacy compatibility alias). The test runner replaces only `PluginContext` capability calls with these mocks; a missing mock fails. The plugin process itself is not an OS sandbox, so tests or plugin code can still access files, network, or shell directly. Treat plugin code as trusted and review it.

When the plugin carries a Skill, add a skill test:

```json
{
  "name": "bundled skill is present",
  "kind": "skill",
  "expect_files": ["SKILL.md"],
  "expect_skill_contains": "example_tool"
}
```

## Scaffold, validate, and package

For a new plugin, initialize a starter source tree:

```text
python <this-skill-directory>/scripts/init_plugin.py <plugin-id> --path <plugins-root> --description "<description>" [--with-skill]
```

Use the installed skill directory returned by `load_skill` for `<this-skill-directory>`. Edit the generated tool, manifest, and tests for the real task.

If the CCWerner CLI or source checkout is available, validate and build with the official commands:

```text
python -m ccwerner plugin build <plugin-source-dir> -o <output.ccwplugin.zip>
python -m ccwerner plugin inspect <output.ccwplugin.zip>
```

Use the project's virtual environment interpreter when running from a CCWerner source checkout. `plugin build` performs static validation (manifest, archive rules, entrypoints, permissions, dependencies, checksums) but does **not** run bundled tests. Fix every reported error, then re-run the build. Installing the archive through the Plugins page or `plugin install` runs the bundled tests; `plugin test <plugin-id> --version <version>` reruns them for an installed package. Do not claim the tests passed until they actually ran and passed.

Install the resulting `.ccwplugin.zip` through the Plugins page; the user confirms all declared permissions once. A failed test leaves that version disabled. After fixing the environment you can rerun tests; after fixing code, build and install a new version. A failed version cannot be enabled with `allow_unverified`.

## Finish

Report the source directory, output archive, plugin id/version, tools, permissions, bundled skill (if any), tests run, and the install/consent step still required. Preserve any existing unrelated plugin code and tests.
