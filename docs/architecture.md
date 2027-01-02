# Architecture

## Shape

```text
CCWerner desktop (Tauri 2 + React)
        │  stdio JSON-RPC / events / server-initiated requests
        ▼
Python sidecar (`python -m ccwerner serve-stdio`)
  ├── Agent runtime: LangChain v1 create_agent + LangGraph SQLite checkpointer
  ├── Core tools (files, shell, web, Python, planning, skills, …)
  ├── Extension manager: skill import/edit, plugin validate → test → install → enable / disable / rollback
  ├── Capability broker: permission checks, approvals, audit
  ├── Plugin workers: separate Python processes over stdio JSON-RPC
  ├── SQLite: extensions, permissions/grants, providers, sessions, messages, runs, attachments
  └── Settings + Windows Credential Manager (keyring, one account per provider)
```

The desktop shell owns windows, file pickers and the sidecar lifecycle. All
agent logic is in Python. The sidecar is never exposed on a network port.

## Repository layout

```text
src/ccwerner/            Python package and CLI
  core/                  model factory, tools, runtime, storage
  extensions/            manifest, archive, skill import, manager, broker, worker, tests
  sidecar/               stdio JSON-RPC server
tests/                   pytest suite
examples/sources/        sample plugin and legacy extension sources
examples/skills/         AstrBot-style raw SKILL.md examples
apps/desktop/            Tauri 2 + React client
docs/                    architecture, skills/plugins spec, security model
```

## Runtime

- `create_agent(model, tools, system_prompt=..., checkpointer=...)` from
  LangChain v1. CCWerner does not implement its own ReAct loop.
- The model is an OpenAI-compatible chat model (`langchain-openai`): providers
  store base URL, models, API key reference and image capability. A session
  selects provider/model/reasoning effort; default provider comes from settings.
  DeepSeek, Qwen-compatible gateways and Ollama's OpenAI endpoint work through
  the same provider abstraction.
- Each provider also stores a maximum output-token limit and a maximum context
  window. The output limit is sent to the Chat Completions request as
  `max_tokens`; both limits and the computed input budget are written into the
  system prompt. The runtime reserves space for the configured output and for
  prompt/tool overhead.
- `create_agent` uses LangChain's `SummarizationMiddleware`. When message tokens
  approach the configured context window (82% of the input budget by default),
  the middleware calls the active model to summarize older history and keeps
  recent messages. Summaries are stored in the LangGraph checkpoint; CCWerner's
  message history remains available to the UI.
- A thin `ChatOpenAI` subclass captures third-party `delta.reasoning_content`
  from streaming chunks (upstream explicitly ignores it) and stores it on the
  message as `reasoning_content`, separate from final assistant text.
- The Settings page stores global LangChain request options in the settings
  table: `stream_chunk_timeout` (default 300 seconds; `0` disables the
  content-chunk silence timeout), request `timeout` (default 120 seconds),
  `max_retries` (0–10, default 2), and `stream_usage` (default off). These are
  passed to every `CCWernerChatOpenAI` construction and apply from the next
  model call. Resolution order is saved setting, then environment
  (`LANGCHAIN_OPENAI_STREAM_CHUNK_TIMEOUT_S`, `CCWERNER_LANGCHAIN_TIMEOUT_S`,
  `CCWERNER_LANGCHAIN_MAX_RETRIES`, `CCWERNER_LANGCHAIN_STREAM_USAGE`), then
  the stated default. A blank settings field falls through to the environment
  and default; `timeout` and `max_retries` accept only their documented ranges.
- Each session has a workspace and one permission mode: view only, workspace
  write or full access. The mode is a ceiling over built-in tools and plugin
  capability approvals; it never expands a plugin's manifest declarations or
  declared scopes.
- Attachments are immutable, content-addressed objects under
  `data/attachments/v1/objects/<sha-prefix>/<sha256><ext>`. Images are decoded
  with Pillow to verify their real format, normalized to bounded 8-bit
  sRGB/sRGBA (long edge 2048, 4,000,000 pixels, 4 MiB encoded target), then
  deduplicated by SHA-256. Text/code/PDF/DOCX/XLSX/PPTX remain on disk; a
  bounded extracted-text sidecar is materialized for document kinds. Legacy
  binary formats and OCR are out of scope.
- Before a run the runtime materializes a workspace mirror at
  `.ccwerner/attachments/<attachment_id>/<safe-name>` (hard link when possible,
  otherwise copy). This reserved tree is excluded from workspace snapshots and
  deliverables, and built-in `write_file`/`edit_file` refuse it. The durable
  user message contains only attachment metadata, SHA-256, dimensions and the
  mirror path. It never contains base64. A model-request middleware replaces
  `[[ccwerner-image-ref:<id>]]` markers with `data:` image blocks only on the
  outgoing provider request, so the LangGraph checkpoint stores references,
  not image bytes. `get_attachment_info`/`read_image` retrieve current-session
  attachments by id; non-vision providers receive a text notice and metadata.
- The LangGraph checkpointer persists threads in SQLite keyed by session id.
  CCWerner also stores UI-facing messages, run summaries and approval decisions.
- Tool calls stream as run events (`tool.started`, `tool.finished`) using the
  model-emitted `tool_calls[].id` as `tool_call_id`, plus measured
  `duration_ms`, structured `error_code`, `job_id` and final status. Assistant
  text streams as `message.delta`.
- Filename discovery has a dedicated bounded `glob_files` (newest mtime first,
  default 100, `offset`/`next_offset`). `grep_files` searches UTF-8 content and
  is no longer named `search_files`. `list_directory` returns 100 entries by
  default; `read_file` returns about 3500-char pages and exposes either
  `next_start_line` or `next_char_offset` for single long lines.
- Core command tools return a structured envelope: `ok`, `exit_code`,
  `timed_out`, `error_code`, `message`, `hint`, `retryable`, `status`, duration
  and bounded output. Codes include `TIMEOUT`, `COMMAND_NOT_FOUND`,
  `ACCESS_DENIED`, `FILE_NOT_FOUND`, `NONZERO_EXIT`, `CANCELLED` and
  `JOB_NOT_FOUND`. The runtime marks `ok=false`, nonzero exits and timeouts as
  errors both in `tool.finished` and in the UI.
- `run_shell` uses PowerShell on Windows (`pwsh`/`powershell`, cmd fallback)
  and `/bin/sh -lc` on POSIX; `python_execute` always uses `sys.executable` or
  the frozen `--python-exec` entry, never a Store `python`/`py` alias. Both
  accept `workdir`, `timeout_ms`, `run_in_background` and per-call approval.
  A foreground timeout is promoted to a sidecar-lifetime background job and
  returns `TIMEOUT` with `job_id`; `job_output` supports paginated incremental
  output and `job_kill` terminates the full process tree. Only caller
  cancellation of a still-foreground call or explicit `job_kill` terminates it.
- A tool middleware measures every tool call and keeps responses within an
  8192-character budget. Larger raw JSON is written intact to
  `data/tool-results/<run>/<call>.txt`; the model receives a deterministic
  preview (`head` 4096, `tail` 1024, `spill_path`, original sizes and error
  fields). The active checkpoint stores the preview, not the unbounded middle.
  `read_file(..., char_offset=..., max_chars=...)` recovers one-line spill
  files exactly in bounded pages. Summarization remains LangChain's
  `SummarizationMiddleware` and operates on the compact durable references.
- Diagnostics are append-only and readable without decoding msgpack:
  `data/logs/sidecar.log` rotates at 2 MB (5 backups); each run writes
  `data/runs/<run_id>.jsonl` with tool call id, redacted args summary, start/finish
  times, duration, exit/error code, output byte count and spill path. The
  `diagnostics.export` RPC creates a zip containing only these logs and a
  manifest; it excludes SQLite, attachments, raw spills and credentials.
- The LangGraph run uses `recursion_limit=100` instead of the default 25 so a
  normal multi-step tool task has room to finish. If a run still hits the graph
  step limit, the runtime stores and emits a clear Chinese step-limit error
  instead of the raw LangGraph traceback.
- Core tools that can execute arbitrary code (`run_shell`, `python_execute`) use
  the same approval channel as capability calls. High-risk shell/Python asks
  once per call even in `full_access`; no session/workspace grant is cached.
- Shell and Python execution attach each command to a per-command Windows Job
  Object (`KILL_ON_JOB_CLOSE`), with a `taskkill /T` fallback. POSIX commands
  use a new process group. Cancellation, explicit `job_kill`, and the low-level
  bounded-command kill path terminate the whole process tree; normal tool
  timeouts promote instead and leave the job observable. Sidecar shutdown
  terminates every running job.
  Sidecar startup marks runs left `running` by a previous process as failed
  with an interrupted-run error.
- Skill loading returns the installed package directory alongside the SKILL.md
  body, so a skill's bundled scripts can be inspected or executed when the
  current permission mode allows it.
- `load_skill` and `read_skill_resource` resolve a skill id, display name, or
  normalized id/name. The built-in skill also accepts the AstrBot-style alias
  `skill-creator`; unknown requests list currently enabled skill ids.
- The manager installs the built-in `skill_create` (AstrBot's skill-creator
  workflow adapted to CCWerner) and `plugin_create` (Plugin authoring) skills
  once per seed version. They are normal editable local skills; deleting one is
  not undone until a future seed version is shipped.

## Local GPU coordination

The local LLM and ComfyUI cannot be resident on the user's 8 GB GPU at the same
time. `ccwerner.core.gpu_coordinator.LocalGPUCoordinator` serializes them inside
each sidecar process:

- Every LLM model call (including context summarization) acquires an async
  `llm_lease`; `_GPULeaseMiddleware` wraps each LangChain model call.
- `run_jobs` holds the same lock for the complete batch (the legacy single
  `run_job` stays for old plugins): after the ComfyUI queue is verified empty,
  wait for active LLM calls, stop the KVMem inference service through its local
  console (`127.0.0.1:18199`), free ComfyUI and capture the idle VRAM baseline,
  then submit **all** workflows via separate `POST /prompt` requests into
  ComfyUI's native FIFO queue (`127.0.0.1:8188`). It waits for each returned
  `prompt_id` through `/history/{prompt_id}` in submission order, saves outputs
  under `outputs/comfyui/`, calls `/free`, waits for `torch_vram_total` to
  return to the idle baseline, then restarts KVMem with the saved active config
  and waits for `state=ready` before returning the aggregated job result.
- On a per-image error or timeout, `run_jobs` cancels the failed job (if still
  running) and every later batch `prompt_id` via
  `/api/jobs/{prompt_id}/cancel` (ComfyUI interrupts running work and removes
  pending work), keeps already completed images, then performs the same
  cleanup/restore once. `errors` and `cancelled_indices` are returned to the
  plugin; `timeout_s` is per-image execution time and queue waiting is not
  counted. There is no hard batch-size cap. The sidecar's worker-call timeout is
  calculated from `jobs.length * timeout_s` (plus per-job and GPU-switch
  overhead) for tools with the `gpu.comfyui` permission instead of the normal
  fixed 120-second plugin timeout, so queued batches are not falsely failed.
- A FIFO lock is shared by all sessions. Other LLM calls queue rather than
  failing; they are never allowed to start while ComfyUI holds the GPU lease.
- A model startup failure leaves the LLM unloaded and reports the error instead
  of risking an overlapping second model. Sidecar startup marks stale
  `running` runs as failed.
- Progress events (`gpu.status`) are emitted as Chinese status text for the
  active tool run: 等待 LLM 结束 / 正在停止 LLM / 正在生成 N 张图片 / 正在释放 ComfyUI /
  正在恢复 LLM / 生成完成. The batch total stays fixed instead of updating after
  every image.

The optional `comfyui-bridge` plugin (v3.0.2) exposes only `generate` and ships
no config catalog or node bindings. It has `fs.read` (workspace) plus
`gpu.comfyui` and `net.http` (`http://127.0.0.1:8188`) permissions. `generate(workflow, jobs, timeout_s)` reads an
API-format workflow JSON by workspace relative path, or by file name from
`comfyui-workflows/` first and then the workspace root, through `ctx.read_text`.
It calls `ctx.comfyui_generate_jobs`; the plugin never controls KVMem directly.
The Skill requires the model to plan the whole multi-image request and make one
`generate` call with all jobs; all jobs share the same workflow.

For every job the plugin deep-copies the workflow and applies only the agreed
fields: positive prompt, optional distinct negative prompt, seed, aspect ratio,
megapixels (also computed width/height for numeric latent controls), and
filename prefix. `__PROMPT__`, `__NEGATIVE_PROMPT__`, `__SEED__`,
`__ASPECT_RATIO__`, `__MEGAPIXELS__`, `__WIDTH__`, `__HEIGHT__`, and `__PREFIX__`
placeholders are replaced first. Without placeholders, it performs best-effort
graph discovery: positive/negative conditioning links lead to text-encoder
nodes, `aspect_ratio`/`megapixels` or numeric latent `width`/`height` fields
get size values, numeric sampler seed fields get the seed, and
`filename_prefix` fields get the prefix. Positive and negative node sets are
kept disjoint (Krea2's negative is a zeroed copy of the positive text node, so
a negative prompt does not overwrite it). For `aspect_ratio` inputs that are
ComfyUI combo widgets (for example `ResolutionSelector`), the plugin requests
`GET /object_info/<class_type>` through the local-origin `net.http` permission
and maps the numeric ratio to the node's exact option (`9:16` becomes
`9:16 (Portrait Widescreen)`). An exact allowed label is kept. If the metadata
request fails or no option matches, the supplied value/fallback is passed
through unchanged so the job still reaches ComfyUI. This is value normalization,
not a rejecting validation layer. No node type, range, allowed-ratio,
negative-capability, model-file, or missing-target validation is done; an
unrecognised or unusual workflow is passed through unchanged and ComfyUI
returns the error or result. Other workflow parameters are never modified.

The sample `examples/comfyui-workflows/krea2-turbo-fast.api.json` is derived
from a verified local ComfyUI API execution using the installed Krea2 turbo
model, text encoder, VAE, and LoRA files. Old `ctx.comfyui_generate`,
`run_job`, and installed v1/v2 plugins remain available for rollback.

## Chat deliverables

The user-facing "交付物" group is part of the chat answer, not a files page.
The agreed behavior is deliberately simple:

- At the start of a run the runtime snapshots ordinary files in the session
  workspace; at the end it diffs size and `mtime_ns` and records every new or
  changed file. Dependency/cache trees (`.git`, `node_modules`, `.venv`,
  `__pycache__`, `.cache`, `.next`, etc.) and OS metadata files are skipped.
  Symlinks are not followed and directories are never deliverables.
- The core `deliver_files(paths)` tool is the only path for files outside the
  workspace. It accepts any local regular file path (absolute outside-workspace
  paths are allowed in every permission mode) and reports bad paths per item
  without failing valid ones.
- Deliverables are persisted in their own table keyed by `session_id` and
  `run_id`, deduplicated by absolute path per run. Assistant messages carry
  `run_id`; `sessions.get` embeds the run's deliverables in that message.
  Existing files are refreshed (`size`/`kind`/`mtime_ns`) when a path is
  recorded again. Only metadata is stored — never file content.
- The runtime emits `deliverables.updated` with the complete list for a run,
  both after an explicit `deliver_files` call and after the final workspace
  diff, before `run.finished`. The live turn replaces its list from this event.
- Chat renders all deliverables as a single labeled group under the assistant
  message. Every file, including images, is a file card (icon, name, size); no
  thumbnails, no extra "show in folder"/"save as"/"copy path" actions. Clicking
  the card calls the Tauri app command `open_local_file` (Rust `open` crate,
  with a regular-file existence check); executable/script files are opened
  without an additional confirmation (explicit user decision). A
  missing file shows 文件已不存在 and its card is disabled.

Core files: `core/deliverables.py` (snapshot, filtering, metadata/classification),
`core/runtime.py` (diff + explicit callback + event), `core/storage.py` (run
association), `core/tools.py` (`deliver_files`), `apps/desktop/src/pages/ChatPage.tsx`
(cards/open action), and `apps/desktop/src/App.tsx` (event handling).

## Sidecar protocol

Newline-delimited JSON-RPC 2.0 over stdin/stdout. Request ids may be strings or
numbers. Server-initiated requests (approval) use their own ids and are answered
by the client with a normal JSON-RPC response.

Client requests:

| Method | Purpose |
| --- | --- |
| `system.hello` | version, workspace, model state |
| `settings.get` / `settings.set` | providers, default workspace, display settings and global LangChain request options |
| `providers.list/create/update/delete/set_default/test` | provider CRUD, keyring storage, connection test and `/models` discovery |
| `sessions.list` / `sessions.create` / `sessions.get` | session metadata and messages |
| `sessions.update` / `sessions.delete` | rename, model/mode/workspace changes and full cascade deletion |
| `chat.send` | start a run; returns `run_id` immediately; events stream |
| `chat.cancel` | terminate the active run for a session; emits `run.cancelled` |
| `runs.list` / `runs.get` / `runs.delete` / `runs.clear` | run history and log deletion |
| `attachments.add` / `attachments.remove` | session-scoped upload validation and cleanup |
| `extensions.list` / `extensions.get` / `extensions.inspect` | installed extensions, one in detail, plan for a plugin archive |
| `extensions.list_skills` | local skills plus plugin-provided skills for the Skills page |
| `extensions.install` | install a plugin after permission consent |
| `extensions.enable` / `extensions.disable` / `extensions.uninstall` / `extensions.rollback` | lifecycle |
| `extensions.test` | re-run extension tests |
| `extensions.grants` / `extensions.revoke_grant` | persistent workspace grants |
| `extensions.inspect_skill` / `extensions.install_skill` | validate and install AstrBot-style raw skill zips |
| `extensions.skill_files` / `extensions.read_skill_file` / `extensions.write_skill_file` | skill file tree and editor |
| `tools.list` | available tools |
| `diagnostics.export` | write a redacted diagnostics zip and return its path/size/count |

Notifications (`method: "event"`): `run.started`, `message.delta`,
`reasoning.delta`,
`tool.started`, `tool.finished`, `skill.loaded`, `gpu.status`, `deliverables.updated`,
`run.finished`, `run.cancelled`, `run.failed`, `extension.changed`, `settings.changed`.
`deliverables.updated` carries the run's complete deliverable list; `gpu.status` carries
the Chinese progress text shown in the chat.

While a run is active, the desktop composer stays editable. A submitted message
is inserted into that session's queue and starts automatically after the active
run ends. The stop control calls `chat.cancel`; generated partial content is
kept, and the runtime closes any interrupted tool call with an explicit
unavailable result before the next turn so the LangGraph thread remains valid.

Server-initiated requests: `approval.request` and `user.question` (the
`ask_user` tool). `approval.request` looks like this:

```json
{
  "jsonrpc": "2.0",
  "id": "srv-7",
  "method": "approval.request",
  "params": {
    "session_id": "…",
    "kind": "plugin",
    "extension_id": "web-researcher",
    "extension_version": "1.0.0",
    "permission": "net.http",
    "scope": "https://api.example.com",
    "risk": "medium",
    "reason": "调用研究数据接口",
    "summary": "POST https://api.example.com/v1/search"
  }
}
```

The client answers `{"jsonrpc":"2.0","id":"srv-7","result":{"decision":"allow_session"}}`
where decision is one of `allow_once`, `allow_session`, `allow_workspace`,
`deny`. A `user.question` is answered with `{"answer": "..."}`.

Protocol lines are UTF-8 JSON with ASCII escaping for non-ASCII payloads. Sidecar
and plugin-worker entry points force UTF-8 stdio so Chinese text and emoji do
not depend on the Windows console code page.

## Permission flow

1. Install: manifest, archive, dependency and checksum validation; the UI shows
   declared permissions and their reasons.
2. Tests: run the plugin's Python in a worker with mocked broker responses for
   declared `PluginContext` capabilities. Missing mocks fail. This is not an OS
   sandbox: plugin code can still call filesystem, network or shell directly.
3. Enable: verified plugins may be enabled by default after install. Unverified
   or failed plugins require an explicit developer override and stay visibly
   flagged.
4. Runtime: every plugin capability request goes through the broker. The broker
   checks the manifest declaration, scope and active grants, asks for approval
   when policy requires it, and writes an audit row.

Session permission modes wrap this flow rather than replacing it:

- `view_only`: file reads and read-only network stay available; file writes,
  shell/Python and mutating plugin capabilities are denied with a `denied:mode`
  audit decision.
- `workspace_write`: built-in file writes are allowed inside the session
  workspace; shell/Python still ask per call; plugin policy is the normal
  install/session/workspace approval policy.
- `full_access`: explicitly selected per session; built-in file tools may leave
  the workspace and plugin calls are auto-approved only within manifest
  declarations/scopes. It is not an OS sandbox. `run_shell`/`python_execute`
  still require a fresh one-time human approval; recursive root/cross-drive
  search is labelled `cross_drive_search` in the request/audit. Most sessions
  and all new sessions default to `workspace_write`.

## Tamper detection

The archive digest and a content digest are stored at install time. Enabling or
starting a worker re-hashes the installed files; a mismatch disables the
extension and surfaces an error. Optional `checksums.txt` in a plugin archive
is verified at install and must list every archive file except itself. Saving
a local skill file from the editor recomputes the content digest and updates
the registry; plugin-provided skills are read-only. Python bytecode caches
(`__pycache__`, `.pyc`, `.pyo`) are rejected in archives and installed package
directories so cached bytecode cannot bypass the digest check.

## Desktop packaging

The Tauri shell owns the window and starts `ccwerner-sidecar` as a bundled
external binary. The sidecar is a PyInstaller one-file build of the same Python
package. A frozen sidecar starts plugin workers by re-invoking itself with
`--plugin-worker <package-dir>`, and `python_execute` uses the internal
`--python-exec <code>` entry so it runs Python rather than sidecar CLI flags.
During development the worker command is
`python -m ccwerner.extensions.worker`. Building the desktop installer needs Node,
a Rust toolchain and WebView2 on the target Windows machine. The documented
standard path uses the MSVC build tools; the implementation has also been built
and verified with a portable GNU toolchain (rustup + MSYS2 MinGW-w64), see
[build-windows-gnu.md](build-windows-gnu.md).
