# Security Model

## What CCWerner protects against

- Unsafe archives: path traversal, absolute paths, symlinks, backslashes, drive
  letters, duplicate entries, oversized packages and zip bombs (bounded by entry
  and size limits).
- Silent capability expansion: a plugin can only use permissions declared in its
  manifest and confirmed at install; scope is checked on every broker call.
- Accidental credential exposure: API keys live in the OS credential store (or
  environment for development) and are never sent to the model or written to
  logs.
- Accidental destructive tool use: built-in shell and Python execution ask for
  approval in workspace-write mode; high-risk plugin calls ask according to
  policy. A session can opt into view-only or full-access mode; full access is
  an explicit, persistently warned downgrade of approvals, not a sandbox.
- Silent capability expansion under a permission mode: even in full-access mode
  a plugin call is first resolved against its manifest declarations and declared
  scope. A mode can restrict capabilities further (view-only) but never widen
  what the plugin declared.
- Attachment disclosure: attachment bytes and extracted text are stored under
  the app data directory per session and are deleted with that session. Images
  are sent to the selected model provider as multimodal content, just like
  prompts and tool output; users should not attach files they do not want that
  provider to receive.
- Tampering with installed files: digests are stored and rechecked before enable
  and worker start.
- Unverified plugins being enabled silently: test failures and missing tests are
  visible states and block enable by default.

## What it does not protect against

Python code plugins run as the current user in a separate worker process. The
capability broker enforces permissions on calls that go through the provided
`PluginContext` and records them. It cannot stop code that imports `os`,
`socket`, `subprocess` or third-party libraries and talks to the operating
system directly.

Therefore:

- Skills are instructions and resources; loading one does not execute code.
- Local skill files can be edited from the skill editor, which recomputes the
  stored content digest. Plugin-provided skills are read-only.
- Code plugins must be labelled **trusted local code required** before install.
- Package tests are smoke tests, not a security audit.
- The broker boundary is a policy and audit boundary, not an OS sandbox.
- Strong OS-level isolation is future work and would change the plugin runtime
  (for example AppContainer/Job Objects on Windows or WASM).

## Chat deliverables

- Automatic deliverable collection only scans the current session workspace.
  It records new or changed ordinary files after a run and skips dependency,
  cache and version-control directories. It does not follow symlinks.
- `deliver_files` is an explicit model tool that accepts any local regular file
  path, including paths outside the workspace and in every permission mode.
  This is an intentional trust decision: a delivered file is a clickable local
  reference, not an upload to a remote service.
- Deliverable rows contain only path, name, kind, size and timestamps. File
  content is never copied into the message, model context or deliverables
  table.
- Clicking a deliverable card opens the file with the OS default handler. Per
  explicit user decision there is no extra confirmation for `.exe`, `.bat`,
  `.ps1` or other executable/script files; clicking such a card may execute
  it. A missing file is disabled and shows `文件已不存在`.

## Trust boundary summary

| Layer | Trust |
| --- | --- |
| Built-in tools | Shipped with CCWerner; shell/Python asks approval in workspace-write mode, is blocked in view-only and auto-approved in full access |
| Local skills | Instructions and resources; no code executed by loading the skill; files editable through the validated editor |
| Plugin-provided skills | Instructions and resources supplied by an enabled plugin; read-only on the Skills page |
| Code plugin workers | Trusted local code; broker-checked when using `PluginContext` |
| Model provider | Receives prompts, attachments (including image content) and tool outputs; API key never enters context |
| Desktop renderer | Local UI; talks to sidecar over stdio only |
| Chat deliverables | Model/workspace-controlled local paths; card click delegates to the OS default file handler |

## Secret handling

- API key input goes to the sidecar through an RPC request and is stored via
  `keyring` (Windows Credential Manager). `settings.get` returns only whether a
  key is present.
- Each provider has its own keyring account. Provider list/update responses and
  `settings.get` return only `api_key_present`/`api_key_source`; API keys are
  never written to conversation state, checkpoints, audit rows or logs.
- Environment overrides `CCWERNER_API_KEY`, `CCWERNER_BASE_URL`, `CCWERNER_MODEL`
  are supported for development.
- Provider API keys and HTTP header values supplied by plugins are not logged.
  Shell command summaries can include credential-like text that the caller put
  on the command line (truncated for display), so avoid passing secrets as shell
  arguments. Shell arguments are not automatically redacted.

## Approval semantics

- `allow_once`: this request only.
- `allow_session`: cached in memory for the current conversation (`session_id`),
  keyed by plugin/version/permission/scope and lost when the sidecar exits. It is
  available for non-high-risk plugin capabilities such as `fs.write`, `net.http`
  and `gpu.comfyui` (when policy prompts; `fs.read` normally uses install
  consent).
  For high-risk `shell.exec` (and built-in shell/Python tools) it is treated as
  `allow_once` and is not cached.
- `allow_workspace`: persisted in SQLite for the workspace and plugin/version/
  permission/scope. For plugin `shell.exec` the UI shows a high-risk warning
  before this option is used. Built-in shell/Python tools do not offer it.
- `deny`: the call fails with a permission error and is audited.
- View-only mode rejects mutating calls before any approval prompt and audits
  them as `denied:mode`. Full-access mode auto-approves permitted calls and
  audits them as `allowed:full_access`, while `resolve_capability` still enforces
  the plugin manifest and scope. Built-in file tools in full access may use
  absolute paths outside the workspace; workspace-write paths stay contained.

No approval is cached across different plugin versions or different scopes.

## Future work

- Optional Ed25519 publisher signatures and a trusted-key store.
- OS-level worker sandboxing on Windows.
- Resource/subject-level permissions beyond workspace and URL origin.
- Network allowlist enforcement at the process level.
