# CCWerner Baseline v1.3 (Frozen Update)

Frozen on 2026-12-22. This update supersedes the v1.2 scope where they differ;
the v1.2 document remains the historical baseline.

> This is a frozen product history. Later changes supersede some details:
> capability “pack” paths are now extension/plugin paths, and provider refresh
> notifications are carried by `settings.changed` instead of the old
> `providers.changed` event.

## Agreed product changes

### 1. Session and log deletion

- Session rows support rename and delete. Deleting a session permanently
  deletes its messages, LangGraph checkpoints, runs, audit rows, attachments,
  and attachment files.
- A running session cannot be deleted or have its workspace changed.
- The Runs page can delete one log row or clear all logs. Log deletion deletes
  the run and the permission-audit rows belonging to that run.
- Destructive actions require a confirmation that says the action cannot be
  undone.

### 2. Reasoning display

- Providers that return `reasoning_content` show a collapsible “思考过程”
  (reasoning) block above the final answer, streaming while the run is active.
- Reasoning is persisted separately from final text and is not re-sent as an
  ordinary assistant message in later turns.
- Providers that do not return reasoning show only the final answer; CCWerner
  does not fabricate reasoning.
- A per-session reasoning-effort value is supported:
  `default` (do not send a parameter), `none`, `low`, `medium`, `high`, `xhigh`.
  It is sent only for the selected provider/model request.
- A setting controls whether persisted reasoning is displayed (default: on).

### 3. Multiple model providers and model menu

- Providers are managed in Settings: add, edit, delete, test connection and
  discover models from the provider's `/models` endpoint.
- DeepSeek API is seeded as a provider entry. Generic custom OpenAI-compatible
  providers (for example a local qwen server) are first-class entries.
- API keys are stored in Windows Credential Manager per provider. The existing
  single-provider configuration migrates into provider entries.
- A provider stores: name, base URL, default model, cached model list,
  temperature, image-input capability, API-key reference, and default flag.
- The composer model menu switches provider/model and reasoning effort for the
  current session. New sessions inherit the default provider/model.
- No DeepSeek account login/OAuth is included in this update.
- No “智能体团队协作”/multi-agent orchestration is included in this update.

### 4. Permission modes

Each session has one mode, selected next to the composer and enforced as a
ceiling over tools, plugin capabilities and approvals:

| Mode | Built-in tools | Plugin capabilities |
| --- | --- | --- |
| 仅可查看 (view only) | Read/list/search files within the workspace; skills; web search/fetch; HTTP GET/HEAD/OPTIONS. Writes, edits, shell, Python and mutating HTTP are denied. | `fs.read` allowed subject to pack consent; `fs.write`, `shell.exec` and mutating `net.http` denied. |
| 工作区内修改 (workspace write) | File read/list/search/write/edit within the workspace. Paths escaping the workspace are rejected. Shell/Python still ask for approval on every call. | Normal v1.2 install-consent and runtime-approval policy. Pack paths remain inside the workspace. |
| 完全权限 (full access) | Built-in tools no longer ask per call; built-in file tools may use paths outside the workspace; shell/Python are auto-approved. | Policy approvals are auto-approved, but manifest declarations and declared scopes are still enforced and never expanded. |

- The mode never makes a plugin call outside its manifest declaration/scope.
- Shell/Python under 工作区内修改 are not an OS sandbox; the approval warning
  must say the command can still affect files outside the workspace.
- Full access shows a persistent warning in the composer and a toast when
  selected.
- New/migrated sessions default to 工作区内修改.

### 5. File attachments

- Composer upload button supports multiple files. Attachments are shown as
  chips before sending, can be removed before sending, and appear on persisted
  user messages.
- Supported first-release types:
  - images: PNG, JPEG, WebP, GIF
  - text/code files (UTF-8 text-like files, including markdown, JSON, YAML, CSV,
    source code and HTML)
  - PDF, DOCX, XLSX, PPTX (text extraction; scanned PDFs without text are
    rejected with an explicit message)
- Legacy `.doc`, `.xls`, `.ppt`, audio/video and arbitrary binary files are not
  supported in this release.
- Limits: 10 files per message, 10 MB per file, bounded extracted text per file
  and per message.
- Text/code/PDF/Office content is injected as labelled context for the model.
  Images are sent as multimodal image content. If the selected provider model
  does not support image input, the request fails clearly rather than silently
  dropping the image.
- Attachment bytes live under the app data directory keyed by session and are
  deleted with the session. Attachment binaries are not written to the user's
  workspace.

### 6. Per-session workspace

- A global default workspace is stored in settings and can be changed in
  Settings with a native folder picker.
- Each session stores its own workspace. New sessions use the current default
  unless the user picks another folder from the composer workspace control.
- A folder must exist (or be created for the default) before it can be used.
  Changing the workspace of a running session is rejected.
- Tool paths, shell/Python cwd, pack grants and plugin workspace scopes use the
  session workspace. Grants made in one workspace are not reused in another.
- The sidebar/chat shows the active workspace path so the permission boundary
  is visible.

### 7. Recommended P0 additions included

- Session rename.
- Provider connection test and `/models` discovery.
- Run-log deletion and clear-all; optional session filter in the Runs page.
- Explicit attachment validation errors and limits in the UI.

## Out of scope for v1.3

- DeepSeek account login.
- Multi-agent/team collaboration.
- PDF/Office OCR for scanned documents and legacy binary Office formats.
- Drag/drop or clipboard image paste as the only upload path (the file picker
  is required; enhancement is optional).
- Untrusted sandboxing of plugin code or shell commands.

## Data and protocol additions

- SQLite tables/migrations for providers and session attachments; new session
  columns: provider, model, reasoning effort, permission mode, workspace.
- Messages gain reasoning text and attachment metadata.
- Audit rows gain `run_id` so run-log deletion can remove exactly its own rows.
  Legacy audit rows without a run id use the run/session time window as a
  fallback.
- Sidecar RPC additions: provider CRUD/test/models, session update/rename,
  run delete/clear, attachment add/remove, settings default workspace, and
  provider-aware session create/update. Existing v1.2 RPCs remain accepted.
- Event additions: `reasoning.delta`, `providers.changed` (later folded into
  `settings.changed`), and attachment/session updates are delivered through
  response data plus existing refresh paths.

## Verification plan

- Migration test from the v1.2 settings/sessions schema.
- Provider CRUD, keyring indirection, connection test against a local fake
  OpenAI-compatible server, and default-provider fallback.
- Mode matrix tests for built-in tools and plugin capabilities, including the
  “full access never expands pack declarations” invariant.
- Attachments tests: image/text/code/PDF/DOCX/XLSX/PPTX parsing, limits,
  rejection cases, session deletion cleanup.
- Session/log deletion tests including audit and checkpoint cleanup.
- Per-session workspace tests and grant isolation across workspaces.
- Sidecar RPC roundtrip and frontend type/build tests.
- Real desktop test with the local qwen OpenAI-compatible provider: reasoning
  display, model switch, reasoning effort, attachment send, workspace switch,
  permission modes, session/log deletion, and a plugin tool call.
