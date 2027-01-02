export type Risk = "low" | "medium" | "high";
export type ExtensionType = "skill" | "plugin";
export type ExtensionStatus = "verified" | "failed" | "unverified";
export type ApprovalChoice = "allow_once" | "allow_session" | "allow_workspace" | "deny";
export type PermissionMode = "view_only" | "workspace_write" | "full_access";
export type ReasoningEffort = "default" | "none" | "low" | "medium" | "high" | "xhigh";

export interface PermissionView {
  id: string;
  scope: string;
  reason: string;
  risk: Risk;
}

export interface ToolView {
  name: string;
  description: string;
}

export interface TestResult {
  name: string;
  status: "passed" | "failed";
  error?: string;
  duration_ms?: number;
}

export interface TestReport {
  status: string;
  passed: number;
  failed: number;
  total: number;
  ran_at: string;
  results: TestResult[];
}

export interface ExtensionSummary {
  id: string;
  name: string;
  version: string;
  description: string;
  type: ExtensionType;
  enabled: boolean;
  test_status: string;
  status: ExtensionStatus;
  verified: boolean;
  needs_trust: boolean;
  install_consent: boolean;
  archive_sha256: string;
  content_sha256: string;
  installed_at: string;
  permissions: PermissionView[];
  tools: ToolView[];
  has_skill: boolean;
  has_tests: boolean;
  test_passed: number;
  test_failed: number;
}

export interface ExtensionManifest {
  id: string;
  name: string;
  version: string;
  description: string;
  type: ExtensionType;
  compat?: { ccwerner?: string };
  dependencies?: { python?: string[] };
  skill?: string | null;
  tests?: string[];
  [key: string]: unknown;
}

export interface ExtensionDetail extends ExtensionSummary {
  manifest: ExtensionManifest;
  tests: Partial<TestReport>;
}

export interface Inspection {
  manifest: ExtensionManifest;
  permissions: PermissionView[];
  tools: ToolView[];
  needs_trust: boolean;
  archive_sha256: string;
  content_sha256: string;
  file_count: number;
  checksums_verified: boolean;
  dependency_issues: string[];
  dependencies_ok: boolean;
  has_tests: boolean;
}

export interface SkillSummary {
  id: string;
  name: string;
  description: string;
  source: "local" | "plugin";
  plugin_id?: string | null;
  plugin_name?: string | null;
  plugin_enabled: boolean;
  editable: boolean;
  extension: ExtensionSummary;
}

export interface SkillArchiveInspection {
  archive_sha256: string;
  skills: {
    id: string;
    name: string;
    description: string;
    file_count: number;
  }[];
}

export interface SkillFileEntry {
  path: string;
  name: string;
  size: number;
  editable: boolean;
}

export interface SkillFileContent {
  path: string;
  content: string;
  size: number;
  editable: boolean;
}

export interface SkillInstallResult {
  installed: ExtensionDetail[];
}

export interface SessionSummary {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
  preview?: string;
  message_count?: number;
  workspace?: string | null;
  provider_id?: string | null;
  model?: string | null;
  reasoning_effort?: ReasoningEffort | string | null;
  permission_mode?: PermissionMode;
}

export interface AttachmentMeta {
  id: string;
  name: string;
  mime: string;
  size: number;
  kind: "image" | "text" | "pdf" | "docx" | "xlsx" | "pptx";
  text_chars?: number;
  session_id?: string;
  created_at?: string;
  original_size?: number;
  original_mime?: string;
  sha256?: string;
  width?: number | null;
  height?: number | null;
  mirror_path?: string;
}

export interface AttachmentInput {
  path?: string;
  name?: string;
  data_base64?: string;
  mime_type?: string;
}

export type DeliverableKind =
  | "image"
  | "pdf"
  | "docx"
  | "xlsx"
  | "pptx"
  | "archive"
  | "code"
  | "text"
  | "other";

export interface DeliverableMeta {
  id: string;
  name: string;
  path: string;
  kind: DeliverableKind;
  size: number;
  exists?: boolean;
  created_at?: string;
}

export interface ChatMessage {
  id: number | string;
  session_id?: string;
  run_id?: string | null;
  role: "user" | "assistant" | "system";
  content: string;
  reasoning_content?: string;
  attachments?: AttachmentMeta[];
  deliverables?: DeliverableMeta[];
  created_at?: string;
}

export interface ToolCallView {
  id: string;
  name: string;
  input?: unknown;
  output?: string;
  status: "running" | "done" | "error";
  duration_ms?: number | null;
  error_code?: string | null;
  job_id?: string | null;
}

export interface LiveTurn {
  runId: string;
  sessionId: string;
  userText: string;
  assistantText: string;
  reasoningText: string;
  attachments: AttachmentMeta[];
  toolCalls: ToolCallView[];
  deliverables: DeliverableMeta[];
  gpuStatus?: string;
  status: "running" | "completed" | "failed" | "cancelled";
  error?: string;
  startedAt: number;
}

export interface QueuedMessage {
  id: string;
  sessionId: string;
  text: string;
  attachments: AttachmentMeta[];
}

export interface AuditRow {
  ts: string;
  run_id?: string | null;
  extension_id?: string | null;
  extension_version?: string | null;
  permission: string;
  scope: string;
  decision: string;
  summary: string;
}

export interface RunRecord {
  id: string;
  session_id: string;
  status: string;
  started_at: string;
  finished_at?: string | null;
  error?: string | null;
  tool_calls: number;
  audit?: AuditRow[];
  tools?: RunToolTrace[];
}

export interface RunToolTrace {
  model_tool_call_id: string;
  name: string;
  args_summary?: string;
  duration_ms?: number | null;
  status: "ok" | "error";
  error_code?: string | null;
  exit_code?: number | null;
  output_bytes?: number;
  returned_chars?: number;
  truncated?: boolean;
  spill_path?: string | null;
  is_error?: boolean;
}

export interface ModelSettings {
  base_url: string;
  model: string;
  temperature: number;
  api_key_present: boolean;
  api_key_source: string;
  env_override: boolean;
  provider_id: string;
  supports_vision: boolean;
  max_output_tokens: number;
  max_context_tokens: number;
  providers: Provider[];
  default_provider_id: string;
  default_workspace: string | null;
  show_reasoning: boolean;
  langchain: LangChainSettings;
  reasoning_effort_options: string[];
}

export interface LangChainSettings {
  stream_chunk_timeout: number | null;
  timeout: number | null;
  max_retries: number | null;
  stream_usage: boolean | null;
}

export interface Provider {
  id: string;
  name: string;
  base_url: string;
  model: string;
  models: string[];
  temperature: number;
  max_output_tokens: number;
  max_context_tokens: number;
  supports_vision: boolean;
  api_key_present: boolean;
  api_key_source: string;
  is_default: boolean;
  created_at: string;
  updated_at: string;
}

export interface ProviderTestResult {
  ok: boolean;
  message: string;
  models: string[];
  provider?: Provider;
}

export interface HelloInfo {
  version: string;
  workspace: string;
  data_dir: string;
  settings: ModelSettings;
  extension_count: number;
  enabled_extension_count: number;
}

export interface GrantRow {
  extension_id: string;
  version: string;
  permission: string;
  scope: string;
  created_at: string;
}

export interface ApprovalRequestPayload {
  session_id: string;
  kind: "plugin" | "tool";
  permission: string;
  scope: string;
  risk: Risk;
  reason: string;
  summary: string;
  extension_id?: string | null;
  extension_version?: string | null;
}

export interface QuestionPayload {
  session_id: string;
  question: string;
  options: string[];
}

export type EventPayload = {
  type: string;
  [key: string]: unknown;
};

export interface ServerRequest {
  id: string;
  method: "approval.request" | "user.question" | string;
  params: ApprovalRequestPayload | QuestionPayload | Record<string, unknown>;
}

export type ThemePreference = "system" | "light" | "dark";
export type AppView = "chat" | "skills" | "plugins" | "runs" | "settings";
