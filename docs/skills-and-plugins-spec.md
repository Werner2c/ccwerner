# CCWerner Skills and Plugins Specification (v2)

CCWerner installs two kinds of objects: **Skills** and **Plugins**. There is no
third "bundle" install type. A Plugin may carry a Skill in addition to its
Python tools; that Skill is read-only on the Skills page and is managed by the
Plugin.

Internally both are stored in the extension registry with `type: skill` or
`type: plugin`. Existing `bundle` records are migrated to `type: plugin` when
the data directory is opened.

## Skills (AstrBot-style raw zip)

A local Skill is installed from an AstrBot-style zip that contains `SKILL.md`.
No CCWerner `manifest.yaml` is accepted on the Skills page.

```text
my-skill.zip
├── SKILL.md
├── references/
└── scripts/
```

- `SKILL.md` may be at the zip root or inside one or more top-level folders.
  Top-level `__MACOSX` entries and common OS metadata files are ignored.
- `SKILL.md` must be UTF-8, begin with closed YAML frontmatter, contain a
  non-empty `description`, and contain a non-empty body. A `name` is optional;
  if present it must be a string. The frontmatter `name` does not have to match
  the folder name, so existing AstrBot zips remain importable.
- The display name is the zip stem when a zip contains one Skill; otherwise it
  is each top-level folder name. The extension id is a lowercase slug
  (letters, digits and hyphens) derived from the display name.
- A zip may contain multiple top-level Skills. Folders with no `SKILL.md` are
  ignored. If no `SKILL.md` is found the import fails.
- A zip containing `manifest.yaml` is rejected by the raw Skill importer with a
  message directing Plugins to the Plugins page and raw Skills to the Skills
  page.
- Re-importing a local Skill with the same id installs the next patch version,
  enables it, and removes the previous local versions. An id already owned by a
  Plugin cannot be overwritten by a Skill.

Imported local Skills are wrapped as a validated `type: skill` record with a
generated manifest and a structural test (`.ccwerner/skill-test.json`). The
zip's original resources are copied into the installed package.

### Default Skill

CCWerner seeds built-in local Skills on startup of a data directory:

- `skill_create` (`skill-create` record id, version `1.0.0`) — adapted from
  AstrBot's skill-creator instructions and ships `scripts/init_skill.py` and
  `scripts/validate_skill.py`.
- `plugin_create` (`plugin-create` record id, version `1.0.0`) — create, test,
  and package CCWerner Plugins. It ships `scripts/init_plugin.py`.

- The default Skill is installed through the same raw-zip pipeline as uploaded
  Skills and is a normal editable local Skill.
- A seed-version marker in the settings table prevents reinstalling it after the
  user uninstalls it. Bumping the marker only re-seeds missing built-in ids; it
  does not overwrite existing built-ins or their user edits. A user can edit
  the installed Skill directly or uninstall/reinstall it to get a newer copy.
- The `load_skill` tool returns both the instructions and the installed package
  `directory`; the bundled scripts can therefore be run when shell/Python
  permissions allow it.
- The built-in skill can be loaded as `skill-create`, `skill_create`, or the
  AstrBot-style alias `skill-creator`. Skill lookup by id is exact by default;
  display names and normalized id/name forms are also accepted when unambiguous,
  and an unknown lookup lists the enabled skill ids.

### Editing Skill files

- Local Skills expose a file tree of their resources and editable UTF-8 text
  files; internal files (`manifest.yaml`, `checksums.txt`, `.ccwerner/`, and the
  manifest's test files) are hidden.
- Saving a local Skill file rewrites the installed file and recomputes the
  content digest. The archive digest stays as installation provenance.
- Skills supplied by Plugins expose their files read-only. Their `tools/` and
  `tests/` directories are not shown; management happens on the Plugins page.
- File paths must be package-relative. Absolute paths, `..`, backslashes, NUL
  bytes, symlinks and internal files are rejected. Files over 1 MiB and binary
  files cannot be opened in the text editor.

## Plugins (manifest archive)

A Plugin archive is a zip containing `manifest.yaml` and Python tools. The
archive may use any `.zip` filename. New `type: bundle` manifests are rejected.

```text
my-plugin.zip
├── manifest.yaml
├── SKILL.md                # optional; the Plugin carries a Skill
├── tools/                  # plugin code
├── resources/              # skill resources
├── tests/                  # JSON test specs
└── checksums.txt           # optional, sha256sum-style, every other file
```

Limits: at most 500 entries, 50 MiB uncompressed total, 10 MiB per file.
Absolute paths, `..`, backslashes, drive letters, symlinks, duplicate normalized
paths and non-regular entries are rejected.

### manifest.yaml

```yaml
schema_version: 1
id: pdf-toolkit
name: PDF Toolkit
version: 1.0.0
description: Extract text from PDF files.
type: plugin

compat:
  ccwerner: ">=0.1.0"

permissions:
  - id: fs.read
    scope: workspace
    reason: Read the PDF selected by the user.

dependencies:
  python:
    - pypdf>=5

tools:
  - name: extract_text
    description: Extract text from a PDF in the workspace.
    entrypoint: tools/pdf.py:extract_text
    parameters:
      type: object
      properties:
        path:
          type: string
      required: [path]
      additionalProperties: false

skill: SKILL.md

tests:
  - tests/extract_text.json
```

Fields:

- `schema_version`: must be `1`.
- `id`: lowercase letters, digits and hyphens; 2-64 chars; starts with a letter
  or digit.
- `version`: semantic version (`MAJOR.MINOR.PATCH`, optional pre-release/build).
- `type`: `plugin`. (The extension registry also has `type: skill` for wrapped
  local Skills; it is not a Plugin manifest type.)
- `compat.ccwerner`: semantic-version specifier; checked at install.
- `permissions`: declarations; see below.
- `dependencies.python`: requirement strings. Dependencies are **checked, not
  auto-installed**. Missing packages fail validation or tests. Pure Python
  modules may be vendored inside the Plugin.
- `tools`: required for a Plugin. `name` is a lowercase identifier; `entrypoint`
  is `relative/path.py:function` inside the Plugin.
- `skill`: optional relative path to a Skill Markdown file. A Plugin may carry
  one Skill and tools together. Enabled Plugins offer their Skill and tools to
  the agent; the Skill is shown read-only on the Skills page.
- `tests`: JSON test files. A Plugin with no tests is installed as `unverified`
  and cannot be enabled unless the developer override is explicit.

## Tool contract

The entrypoint function is synchronous and has this signature:

```python
from ccwerner.extensions.worker import PluginContext

def extract_text(args: dict, ctx: PluginContext):
    path = args["path"]
    text = ctx.read_text(path)            # requires fs.read
    return {"path": path, "characters": len(text)}
```

`args` is the validated JSON-schema arguments object. The return value must be
JSON-serializable. The host exposes it to LangChain as
`<plugin id>__<tool name>` with a Pydantic validation model built from
`parameters`.

`ctx` methods (each call becomes a broker request):

| Method | Permission | Result |
| --- | --- | --- |
| `ctx.read_text(path)` | `fs.read` | UTF-8 text content (replacement for invalid bytes) |
| `ctx.write_text(path, text)` | `fs.write` | `{"ok": true, "path": ...}` |
| `ctx.http_request(method, url, headers=None, body=None)` | `net.http` scoped to URL origin | `{"status", "headers", "body"}` |
| `ctx.run_command(command, timeout_s=60)` | `shell.exec` | `{"exit_code", "stdout", "stderr"}` |
| `ctx.comfyui_generate_jobs(workflows, config_id, label="", timeout_s=600)` | `gpu.comfyui` | current host-managed batch result with `jobs`, `errors`, `cancelled_indices` and saved image paths |
| `ctx.comfyui_generate(workflow, config_id, label="", timeout_s=600)` | `gpu.comfyui` | legacy single-workflow compatibility; use `comfyui_generate_jobs` for new plugins |

Paths are workspace-relative. Network scope must exactly match a declared
origin, for example `https://api.example.com`.

## Permissions

| id | Allowed scope | Risk | Runtime policy |
| --- | --- | --- | --- |
| `fs.read` | `workspace` | low | allowed by install consent |
| `fs.write` | `workspace` | medium | asks once per plugin/version/session |
| `net.http` | exact URL origin | medium | asks once per plugin/version/origin/session |
| `shell.exec` | `workspace` | high | asks on every call unless a workspace grant exists |
| `gpu.comfyui` | `workspace` | medium | asks once per session unless granted; the host runs the ComfyUI workflow and switches local LLM/ComfyUI GPU ownership |

Duplicate `(id, scope)` declarations are rejected. A constant `reason` is shown
with every approval. At install the user must explicitly confirm every declared
permission; consent is recorded per plugin version. A zero-permission plugin
needs no permission checkbox. Local Skills have no permissions and do not run
Python code on install or load; bundled scripts are ordinary resources and can
only be run by the model through approved shell/Python tools.

Runtime approval semantics:

- `fs.read` is allowed by install consent inside the workspace.
- `fs.write` and `net.http` ask once per plugin/version/permission/scope per
  conversation unless the user grants them for the conversation or workspace.
- `shell.exec` always asks on every call and does not cache a session grant.
  Only an explicit workspace grant suppresses later prompts. Built-in shell and
  Python tools never receive a persistent workspace grant.

## Tests

Each test file is JSON. Plugin tests call one declared tool with arguments and
mock the host:

```json
{
  "name": "echo returns text",
  "tool": "echo_text",
  "arguments": {"text": "hello"},
  "mocks": {
    "read_text": {"content": "sample"}
  },
  "expect": {"contains": "hello"}
}
```

`expect` supports `equals`, `contains` and `not_contains` on the serialized
result. `mocks` keys are `read_text`, `write_text`, `http_request`,
`run_command`, `comfyui_generate_jobs` (legacy alias `comfyui_generate`). A
capability call without a mock fails the test. Only broker requests are mocked;
the test process is not an OS sandbox, so directly calling filesystem, network
or shell APIs inside plugin code is still possible and remains trusted code.

Skill tests check structure:

```json
{
  "name": "skill has instructions",
  "kind": "skill",
  "expect_files": ["SKILL.md"],
  "expect_skill_contains": "When to use"
}
```

Local raw Skills receive a generated structural test. Test status is local
evidence only. `verified` means "the bundled tests passed on this machine"; it
is not a security audit.

## Lifecycle and storage

- Installed versions live under `<data>/extensions/<id>/<version>/`.
- Only one version of an extension id may be enabled at a time.
- Install runs validation then tests; failed tests store the object as disabled
  and a failed version cannot be enabled, even with an override. Fix it and
  install a new version, or rerun the tests after the environment is repaired.
- Plugins with no tests are `unverified`, require `allow_unverified=true` to
  enable and stay flagged.
- `rollback` enables the most recent previously enabled version.
- Archive and content digests are rechecked before enable and before a worker
  starts.
- Uninstall removes installed files and registry rows; persistent grants for the
  plugin are revoked.
- Data from older CCWerner versions is migrated when opened: legacy database
  tables and installed files move to the `extensions` naming, and old `bundle`
  records become Plugins. Their Skills appear read-only on the Skills page.
