# CCWerner Repository Guide

Before building or changing any UI, read [DESIGN.md](DESIGN.md).

Before changing the agent runtime, skills/plugins, permissions, or the sidecar
protocol, read:

- [docs/architecture.md](docs/architecture.md)
- [docs/skills-and-plugins-spec.md](docs/skills-and-plugins-spec.md)
- [docs/security-model.md](docs/security-model.md)

## Non-negotiables

- CCWerner is built on LangChain v1 `create_agent` + LangGraph. Do not hand-roll
  an agent loop.
- There are two installable object kinds: Skills and Plugins. Local Skills use
  AstrBot-style raw `SKILL.md` zips; Plugins use `manifest.yaml` archives and
  may carry a read-only Skill alongside their tools. There is no `bundle` type.
- Installing a Plugin is a verification and consent pipeline, not
  "unzip and enable". Local Skills are validated before installation and their
  files are rehashed when edited.
- Code Plugins run in a separate worker process. Host-side capabilities are only
  reached through the capability broker.
- Subprocess isolation is not an OS sandbox. Never describe the broker as
  protection against malicious code that talks to the OS directly.
- Providers carry output-token and context-window limits. Pass the output limit
  to the model, state both limits in the system prompt, and use LangChain's
  `SummarizationMiddleware` (not a hand-written loop) for automatic context
  compression near the limit.
- The built-in `skill_create` default skill is installed once per data
  directory through the raw `SKILL.md` pipeline and stays editable in the
  Skills page.
- `plugin_create` is the companion built-in skill for authoring testable
  CCWerner Plugin archives.
- Chat deliverables are automatic workspace changes (excluding dependency/cache
  directories) plus explicit `deliver_files` for any local path. Render every
  deliverable as a file card under the assistant answer (no inline image
  previews), whole-card click opens with the system default app, no extra
  confirmation even for executables, and never collapse the list. Persist cards
  by run/session and show `文件已不存在` for missing files.
- Local LLM calls and ComfyUI jobs must share the sidecar's
  `LocalGPUCoordinator`; never allow both models to run at once. Plugin
  ComfyUI work goes through the `gpu.comfyui` host capability, not direct
  process control. Multi-image requests use one `jobs[]` call through
  ComfyUI's native FIFO queue: stop the LLM once, wait for every queued job,
  then restart the LLM once. A failure cancels all remaining `prompt_id`s.
- ComfyUI Bridge is workflow-agnostic: the model chooses an API-format JSON by
  workspace file name (default `comfyui-workflows/`), and the plugin only
  injects positive/negative prompt, seed, aspect ratio, megapixels and prefix
  (placeholders first, then best-effort graph auto-detection) before running.
  Do not reintroduce config presets, node bindings, allowed-ratio lists or
  range/model validation; unknown fields are left untouched and ComfyUI decides.
  For combo aspect-ratio inputs, always normalize short numeric ratios like
  `9:16` to the node's exact option from ComfyUI `/object_info/<class_type>`
  before queueing; never make the LLM guess the full label.
- Do not bundle Apple fonts, SF Symbols, or Apple artwork. Use the system font
  stack and open-source icons.
- Keep the core light: no bundled Chromium runtime, no vector database, no
  external database service. Heavy features belong in optional Plugins.
- UI copy is English in code and Chinese in user-facing product surfaces unless
  a feature explicitly needs another language.
