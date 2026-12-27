# Examples

| Path | Kind | What it demonstrates |
| --- | --- | --- |
| `skills/repo-conventions` | AstrBot-style raw Skill | `SKILL.md` plus a resource; import the built `dist/repo-conventions.zip` on the Skills page or with `ccwerner skill install` |
| `sources/workspace-notes` | Plugin | `type: plugin` with two Python tools and a carried Skill; install the built `dist/workspace-notes-1.0.0.ccwplugin.zip` on the Plugins page |
| `sources/comfyui-bridge` | Plugin | current 3.0.2 ComfyUI Bridge; one `generate` tool accepts a workflow plus a batch of jobs, and uses `fs.read`, `gpu.comfyui`, and local `net.http` |
| `sources/repo-conventions` | Legacy extension source | Internal source used by tests for the `type: skill` manifest path; it is not the raw Skill upload format |
| `comfyui-workflows/krea2-turbo-fast.api.json` | Workflow example | API-format ComfyUI workflow used by the real GPU and desktop end-to-end checks |

Build or rebuild the plugin archive from the repository root:

```powershell
.\.venv\Scripts\ccwerner plugin build examples\sources\workspace-notes -o examples\dist\workspace-notes-1.0.0.ccwplugin.zip
```

The build command writes `checksums.txt` in a temporary copy and never mutates
the source directory. `checksums.txt` is verified at plugin install time.
`plugin build` is static validation only; bundled tests run when the archive is
installed (or later through `plugin test` for an installed version).

Rebuild the ComfyUI Bridge archive and keep the published copy in sync:

```powershell
.\.venv\Scripts\ccwerner plugin build examples\sources\comfyui-bridge -o examples\dist\comfyui-bridge-3.0.2.ccwplugin.zip
Copy-Item examples\dist\comfyui-bridge-3.0.2.ccwplugin.zip dist\plugins\comfyui-bridge-3.0.2.ccwplugin.zip
```

The raw skill example is a plain zip containing one top-level `repo-conventions`
folder. Upload `examples\dist\repo-conventions.zip` on the Skills page or run:

```powershell
.\.venv\Scripts\ccwerner skill install examples\dist\repo-conventions.zip
```

To try the demo flow in the browser UI, run `npm run dev` in `apps/desktop` and
open 技能 or 插件. The browser uses the demo bridge; the real desktop app reads
zip paths from the native file picker / drag-drop and runs them through the
Python extension manager.
