import type { Bridge, BridgeStatus } from "./bridge";
import type {
  AttachmentMeta,
  ApprovalRequestPayload,
  AuditRow,
  ChatMessage,
  DeliverableMeta,
  EventPayload,
  HelloInfo,
  Inspection,
  ModelSettings,
  ExtensionDetail,
  ExtensionSummary,
  PermissionView,
  Provider,
  RunRecord,
  ServerRequest,
  SessionSummary,
  SkillArchiveInspection,
  SkillFileContent,
  SkillFileEntry,
  SkillSummary,
  TestReport,
} from "./types";

const sleep = (ms: number) => new Promise((resolve) => window.setTimeout(resolve, ms));
const iso = (offsetMs = 0) => new Date(Date.now() - offsetMs).toISOString();
const clone = <T,>(value: T): T => JSON.parse(JSON.stringify(value)) as T;

class DemoRunCancelledError extends Error {}

const FS_READ: PermissionView = {
  id: "fs.read",
  scope: "workspace",
  reason: "Read files the user explicitly asks CCWerner to inspect.",
  risk: "low",
};
const FS_WRITE: PermissionView = {
  id: "fs.write",
  scope: "workspace",
  reason: "Save generated notes inside the current workspace.",
  risk: "medium",
};
const NET_HTTP: PermissionView = {
  id: "net.http",
  scope: "https://api.example.com",
  reason: "Call the research API declared by this plugin.",
  risk: "medium",
};

function makeReport(results: { name: string; status: "passed" | "failed"; error?: string }[]): TestReport {
  const passed = results.filter((r) => r.status === "passed").length;
  const failed = results.length - passed;
  return {
    status: results.length === 0 ? "unverified" : failed === 0 ? "passed" : "failed",
    passed,
    failed,
    total: results.length,
    ran_at: iso(3_600_000),
    results,
  };
}

function makeExtension(input: {
  id: string;
  name: string;
  version: string;
  description: string;
  type: "skill" | "plugin";
  enabled: boolean;
  permissions: PermissionView[];
  tools?: { name: string; description: string }[];
  tests: TestReport;
  installedAt?: string;
  hasSkill?: boolean;
}): ExtensionDetail {
  const needsTrust = Boolean(input.tools?.length);
  const status = input.tests.status === "failed" ? "failed" : input.tests.status === "passed" ? "verified" : "unverified";
  return {
    id: input.id,
    name: input.name,
    version: input.version,
    description: input.description,
    type: input.type,
    enabled: input.enabled,
    test_status: input.tests.status,
    status,
    verified: status === "verified",
    needs_trust: needsTrust,
    install_consent: true,
    archive_sha256: "a3f1c9e4b27d8a61f0e4c2b7d9a6e3f18c5b7d2a4e6f8c1b3d5e7f9a2c4b6d8e",
    content_sha256: "7c2e9f1a4b6d8c0e2f4a6b8c0d2e4f6a8b0c2d4e6f8a0b2c4d6e8f0a2b4c6d8e",
    installed_at: input.installedAt ?? iso(86_400_000),
    permissions: input.permissions,
    tools: input.tools ?? [],
    has_skill: input.hasSkill ?? true,
    has_tests: input.tests.total > 0,
    test_passed: input.tests.passed,
    test_failed: input.tests.failed,
    manifest: {
      id: input.id,
      name: input.name,
      version: input.version,
      description: input.description,
      type: input.type,
      compat: { ccwerner: ">=0.1.0" },
      skill: "SKILL.md",
      tests: input.tests.results.map((_r, i) => `tests/test-${i + 1}.json`),
    },
    tests: input.tests,
  };
}

/**
 * Browser-only demo transport. It mirrors the sidecar RPC surface so the UI can
 * be reviewed without spawning Python. The desktop app never uses this bridge.
 */
export class MockBridge implements Bridge {
  readonly mode = "demo" as const;
  private started = false;
  private sessionSeq = 100;
  private runSeq = 100;
  private activeSessionRuns = new Map<string, string>();
  private cancelledRuns = new Set<string>();
  private pendingServerSessions = new Map<string, string>();
  private serverSeq = 0;
  private eventHandlers = new Set<(event: EventPayload) => void>();
  private serverRequestHandlers = new Set<(request: ServerRequest) => void>();
  private statusHandlers = new Set<(status: BridgeStatus) => void>();
  private pendingServer = new Map<string, (result: Record<string, unknown>) => void>();
  private settings: ModelSettings = {
    base_url: "http://127.0.0.1:18200/v1",
    model: "qwen4",
    temperature: 0.2,
    api_key_present: true,
    api_key_source: "demo",
    env_override: false,
    provider_id: "qwen-demo",
    supports_vision: true,
    max_output_tokens: 8192,
    max_context_tokens: 128000,
    providers: [
      {
        id: "deepseek",
        name: "DeepSeek API",
        base_url: "https://api.deepseek.com/v1",
        model: "deepseek-chat",
        models: ["deepseek-chat", "deepseek-reasoner"],
        temperature: 0.2,
        max_output_tokens: 8192,
        max_context_tokens: 128000,
        supports_vision: false,
        api_key_present: false,
        api_key_source: "none",
        is_default: false,
        created_at: iso(86_400_000),
        updated_at: iso(86_400_000),
      },
      {
        id: "qwen-demo",
        name: "本地 Qwen",
        base_url: "http://127.0.0.1:18200/v1",
        model: "qwen4",
        models: ["qwen4"],
        temperature: 0.2,
        max_output_tokens: 8192,
        max_context_tokens: 128000,
        supports_vision: true,
        api_key_present: true,
        api_key_source: "demo",
        is_default: true,
        created_at: iso(43_200_000),
        updated_at: iso(43_200_000),
      },
    ],
    default_provider_id: "qwen-demo",
    default_workspace: "C:\\Users\\demo\\Documents\\CCWerner",
    show_reasoning: true,
    langchain: {
      stream_chunk_timeout: null,
      timeout: null,
      max_retries: null,
      stream_usage: null,
    },
    reasoning_effort_options: ["default", "none", "low", "medium", "high", "xhigh"],
  };
  private sessions: (SessionSummary & { messages: ChatMessage[] })[] = [];
  private extensions: ExtensionDetail[] = [];
  private skillFiles = new Map<string, Record<string, string>>();
  private runs: RunRecord[] = [];
  private attachments = new Map<string, AttachmentMeta>();
  private inspectTemplate: Inspection;

  constructor() {
    this.seedSessions();
    this.seedExtensions();
    this.seedRuns();
    this.inspectTemplate = {
      manifest: {
        id: "research-brief",
        name: "Research Brief",
        version: "1.0.0",
        description: "Turn a research API response into a short, cited brief.",
        type: "plugin",
        compat: { ccwerner: ">=0.1.0" },
        skill: "SKILL.md",
        tests: ["tests/smoke.json"],
      },
      permissions: [FS_READ, NET_HTTP],
      tools: [
        {
          name: "fetch_summary",
          description: "Call the research API and return a normalized summary.",
        },
      ],
      needs_trust: true,
      archive_sha256: "9b2d4f6a8c0e2f4a6b8c0d2e4f6a8b0c2d4e6f8a0b2c4d6e8f0a2b4c6d8e0f2a",
      content_sha256: "1d3f5a7c9e0b2d4f6a8c0e2f4a6b8c0d2e4f6a8b0c2d4e6f8a0b2c4d6e8f0a2b4",
      file_count: 6,
      checksums_verified: true,
      dependency_issues: [],
      dependencies_ok: true,
      has_tests: true,
    };
  }

  private seedSessions() {
    const first: SessionSummary & { messages: ChatMessage[] } = {
      id: "demo-session-1",
      title: "发布前检查清单",
      created_at: iso(9_000_000),
      updated_at: iso(1_800_000),
      preview: "已为你梳理出发布前需要确认的四个层次。",
      message_count: 2,
      workspace: this.settings.default_workspace ?? undefined,
      provider_id: "qwen-demo",
      model: "qwen4",
      reasoning_effort: "default",
      permission_mode: "workspace_write",
      messages: [
        {
          id: 1,
          session_id: "demo-session-1",
          role: "user",
          content: "帮我梳理一下 CCWerner 发布前必须检查哪些项。",
          created_at: iso(9_000_000),
        },
        {
          id: 2,
          session_id: "demo-session-1",
          role: "assistant",
          content:
            "## 发布前检查清单\n\n我会按四个层次来确认：\n\n1. **技能与插件**：上传、安装、测试、启用、回滚是否都能走通。\n2. **权限边界**：每次能力调用是否经过代理，拒绝是否留下审计记录。\n3. **桌面端**：聊天、审批 sheet、技能与插件管理和运行记录是否正常。\n4. **打包**：安装包内置 Python sidecar，目标机器无需另装运行环境。\n\n> 发布前最重要的一条：不要把「本地验证测试通过」说成「安全审计通过」。\n\n需要的话，我可以把这份清单保存为 Markdown 笔记。",
  reasoning_content:
    "用户想要一份发布前检查清单。我先把检查范围分为技能与插件、权限、桌面端和打包四层，再给出最重要的提醒。",
  deliverables: [
    {
      id: "demo-deliverable-1",
      name: "发布前检查清单.md",
      path: "C:\\demo\\workspace\\发布前检查清单.md",
      kind: "text",
      size: 2840,
      exists: true,
    },
    {
      id: "demo-deliverable-2",
      name: "release-checklist.pdf",
      path: "C:\\demo\\workspace\\release-checklist.pdf",
      kind: "pdf",
      size: 184320,
      exists: true,
    },
  ] satisfies DeliverableMeta[],
  created_at: iso(1_800_000),
        },
      ],
    };
    const second: SessionSummary & { messages: ChatMessage[] } = {
      id: "demo-session-2",
      title: "workspace-notes 的权限",
      created_at: iso(20_000_000),
      updated_at: iso(18_000_000),
      preview: "fs.read 由安装同意放行，fs.write 首次使用时会询问。",
      message_count: 2,
      workspace: this.settings.default_workspace ?? undefined,
      provider_id: "qwen-demo",
      model: "qwen4",
      reasoning_effort: "default",
      permission_mode: "workspace_write",
      messages: [
        {
          id: 3,
          session_id: "demo-session-2",
          role: "user",
          content: "workspace-notes 这个插件会请求哪些权限？",
          created_at: iso(20_000_000),
        },
        {
          id: 4,
          session_id: "demo-session-2",
          role: "assistant",
          content:
            "`workspace-notes` 声明了两项权限：\n\n- `fs.read`，作用域是当前工作区，低风险，安装同意后可直接放行。\n- `fs.write`，作用域是当前工作区，中风险，首次写入时会请你确认。\n\n权限只约束经过 `PluginContext` 的调用；代码插件本身仍被标记为需要信任的本地代码。",
          created_at: iso(18_000_000),
        },
      ],
    };
    this.sessions = [first, second];
  }

  private seedExtensions() {
    this.extensions = [
      makeExtension({
        id: "skill-create",
        name: "skill_create",
        version: "1.0.0",
        description:
          "Create, revise, and validate CCWerner skills as AstrBot-style SKILL.md bundles.",
        type: "skill",
        enabled: true,
        permissions: [],
        tests: makeReport([{ name: "SKILL.md is present", status: "passed" }]),
        installedAt: iso(259_200_000),
      }),
      makeExtension({
        id: "repo-conventions",
        name: "Repo Conventions",
        version: "1.0.0",
        description: "在修改仓库前读取项目自己的规则与检查清单。",
        type: "skill",
        enabled: true,
        permissions: [],
        tests: makeReport([{ name: "skill and resources are present", status: "passed" }]),
        installedAt: iso(172_800_000),
      }),
      makeExtension({
        id: "workspace-notes",
        name: "Workspace Notes",
        version: "1.0.0",
        description: "创建 Markdown 笔记，并读取笔记的标题大纲。",
        type: "plugin",
        enabled: true,
        permissions: [FS_READ, FS_WRITE],
        tools: [
          { name: "outline_note", description: "Read a Markdown note and return its heading outline." },
          { name: "create_note", description: "Create or overwrite a Markdown note in the workspace." },
        ],
        tests: makeReport([
          { name: "skill and tools are present", status: "passed" },
          { name: "outline_note returns headings", status: "passed" },
          { name: "create_note writes through the mock broker", status: "passed" },
        ]),
        installedAt: iso(86_400_000),
      }),
      makeExtension({
        id: "release-checklist",
        name: "Release Checklist",
        version: "0.9.0",
        description: "一份用于人工确认的发布流程提示词，尚未附带测试。",
        type: "skill",
        enabled: false,
        permissions: [],
        tests: makeReport([]),
        installedAt: iso(43_200_000),
      }),
      makeExtension({
        id: "pdf-export-legacy",
        name: "PDF Export (Legacy)",
        version: "0.4.2",
        description: "旧版 PDF 文本提取工具，测试在当前版本上失败。",
        type: "plugin",
        hasSkill: false,
        enabled: false,
        permissions: [FS_READ],
        tools: [{ name: "extract_text", description: "Extract text from a PDF file." }],
        tests: makeReport([
          { name: "module imports cleanly", status: "passed" },
          {
            name: "extract_text returns text",
            status: "failed",
            error: "ModuleNotFoundError: No module named 'pypdf'",
          },
        ]),
        installedAt: iso(259_200_000),
      }),
    ];
    this.skillFiles = new Map<string, Record<string, string>>([
      [
        "skill-create",
        {
          "SKILL.md":
            "---\nname: skill-create\ndescription: Create, revise, and validate CCWerner skills as AstrBot-style SKILL.md bundles.\n---\n\n# Create CCWerner Skills\n\nCreate focused SKILL.md instruction bundles, add only necessary resources, and validate them before packaging.\n",
          "scripts/init_skill.py": '"""Initialize a minimal skill directory."""\n',
          "scripts/validate_skill.py": '"""Validate a skill directory."""\n',
        },
      ],
      [
        "repo-conventions",
        {
          "SKILL.md":
            "---\nname: Repo Conventions\ndescription: 在修改仓库前读取项目自己的规则与检查清单。\n---\n\n先阅读仓库约定，再开始修改。\n",
          "references/checklist.md": "# 自定义检查清单\n\n- 保持变更聚焦\n- 写清验证步骤\n",
        },
      ],
      [
        "workspace-notes",
        {
          "SKILL.md":
            "---\nname: Workspace Notes\ndescription: 创建 Markdown 笔记，并读取笔记的标题大纲。\n---\n\n需要记录内容时，使用插件提供的笔记工具。\n",
          "references/note-format.md": "# 笔记格式\n\n标题从一级标题开始，保持层级清晰。\n",
        },
      ],
      [
        "release-checklist",
        {
          "SKILL.md":
            "---\nname: Release Checklist\ndescription: 一份用于人工确认的发布流程提示词。\n---\n\n逐项确认发布前检查项。\n",
        },
      ],
    ]);
  }

  private seedRuns() {
    const audit: AuditRow[] = [
      {
        ts: iso(2_000_000),
        extension_id: "workspace-notes",
        extension_version: "1.0.0",
        permission: "fs.write",
        scope: "workspace",
        decision: "allowed:once",
        summary: "Write workspace file: notes/release-checklist.md",
      },
      {
        ts: iso(2_400_000),
        extension_id: "workspace-notes",
        extension_version: "1.0.0",
        permission: "fs.read",
        scope: "workspace",
        decision: "allowed:install_consent",
        summary: "Read workspace file: README.md",
      },
    ];
    this.runs = [
      {
        id: "demo-run-1",
        session_id: "demo-session-1",
        status: "completed",
        started_at: iso(2_500_000),
        finished_at: iso(2_000_000),
        tool_calls: 2,
        audit,
      },
      {
        id: "demo-run-2",
        session_id: "demo-session-2",
        status: "completed",
        started_at: iso(18_500_000),
        finished_at: iso(18_000_000),
        tool_calls: 0,
        audit: [],
      },
      {
        id: "demo-run-3",
        session_id: "demo-session-2",
        status: "failed",
        started_at: iso(28_000_000),
        finished_at: iso(27_500_000),
        tool_calls: 1,
        error: "Model endpoint returned HTTP 401 (invalid demo credential).",
        audit: [],
      },
    ];
  }

  async start(): Promise<void> {
    this.started = true;
    this.statusHandlers.forEach((handler) => handler({ connected: true }));
  }

  stop(): void {
    this.started = false;
  }

  onEvent(handler: (event: EventPayload) => void): () => void {
    this.eventHandlers.add(handler);
    return () => this.eventHandlers.delete(handler);
  }

  onServerRequest(handler: (request: ServerRequest) => void): () => void {
    this.serverRequestHandlers.add(handler);
    return () => this.serverRequestHandlers.delete(handler);
  }

  onStatus(handler: (status: BridgeStatus) => void): () => void {
    this.statusHandlers.add(handler);
    return () => this.statusHandlers.delete(handler);
  }

  private async emit(type: string, payload: Record<string, unknown> = {}): Promise<void> {
    await sleep(0);
    this.eventHandlers.forEach((handler) => handler({ type, ...payload }));
  }

  private requestFromServer(
    method: string,
    params: ApprovalRequestPayload | Record<string, unknown>,
  ): Promise<Record<string, unknown>> {
    this.serverSeq += 1;
    const id = `demo-server-${this.serverSeq}`;
    return new Promise((resolve) => {
      this.pendingServer.set(id, resolve);
      const sessionId = params.session_id;
      if (typeof sessionId === "string") this.pendingServerSessions.set(id, sessionId);
      this.serverRequestHandlers.forEach((handler) =>
        handler({ id, method, params: params as ServerRequest["params"] }),
      );
    });
  }

  async respond(id: string, result: Record<string, unknown>): Promise<void> {
    const resolve = this.pendingServer.get(id);
    if (resolve) {
      this.pendingServer.delete(id);
      this.pendingServerSessions.delete(id);
      resolve(result);
    }
  }

  private findSession(sessionId: string) {
    const session = this.sessions.find((s) => s.id === sessionId);
    if (!session) throw new Error("Session not found");
    return session;
  }

  private assertRunActive(runId: string) {
    if (this.cancelledRuns.has(runId)) throw new DemoRunCancelledError("Run cancelled");
  }

  private async demoSleep(runId: string, ms: number) {
    await sleep(ms);
    this.assertRunActive(runId);
  }

  private findExtension(extensionId: string, version?: string): ExtensionDetail {
    const extension = this.extensions.find(
      (p) => p.id === extensionId && (version == null || p.version === version),
    );
    if (!extension) {
      throw new Error(`Extension not installed: ${extensionId}@${version ?? "*"}`);
    }
    return extension;
  }

  private skillNameFromPath(path: string): string {
    const filename = path.split(/[\\/]/).pop() || "skill.zip";
    return (filename.replace(/\.zip$/i, "") || "skill").replace(/\s+/g, "_").slice(0, 80);
  }

  private slug(value: string): string {
    const slug = value
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-+|-+$/g, "")
      .slice(0, 64);
    if (!slug) return `skill-${Date.now()}`;
    return slug.length < 2 ? `skill-${slug}` : slug;
  }

  private refreshSettingsDerived() {
    const defaultProvider =
      this.settings.providers.find((provider) => provider.id === this.settings.default_provider_id) ??
      this.settings.providers[0];
    this.settings.providers = this.settings.providers.map((provider) => ({
      ...provider,
      is_default: provider.id === this.settings.default_provider_id,
    }));
    if (defaultProvider) {
      this.settings.provider_id = defaultProvider.id;
      this.settings.base_url = defaultProvider.base_url;
      this.settings.model = defaultProvider.model;
      this.settings.temperature = defaultProvider.temperature;
      this.settings.api_key_present = defaultProvider.api_key_present;
    this.settings.api_key_source = defaultProvider.api_key_source;
    this.settings.supports_vision = defaultProvider.supports_vision;
    this.settings.max_output_tokens = defaultProvider.max_output_tokens;
    this.settings.max_context_tokens = defaultProvider.max_context_tokens;
    }
  }

  private async emitSettingsChanged() {
    this.refreshSettingsDerived();
    await this.emit("settings.changed", { ...this.settings });
    return this.settings;
  }

  private providerById(providerId: string): Provider {
    const provider = this.settings.providers.find((item) => item.id === providerId);
    if (!provider) throw new Error(`Provider not found: ${providerId}`);
    return provider;
  }

  async request<T = unknown>(method: string, params: Record<string, unknown> = {}): Promise<T> {
    if (!this.started) throw new Error("演示桥接尚未启动");
    await sleep(35);
    const result = await this.handle(method, params);
    return clone(result) as T;
  }

  private async handle(method: string, params: Record<string, unknown>): Promise<unknown> {
    switch (method) {
      case "system.hello": {
        const hello: HelloInfo = {
          version: "0.2.0",
          workspace: this.settings.default_workspace ?? "C:\\Users\\demo\\Documents\\CCWerner",
          data_dir: "C:\\Users\\demo\\AppData\\Roaming\\com.ccwerner.app",
          settings: this.settings,
          extension_count: this.extensions.length,
          enabled_extension_count: this.extensions.filter((p) => p.enabled).length,
        };
        return hello;
      }
      case "settings.get":
        return this.settings;
      case "settings.set": {
        const defaultProvider =
          this.settings.providers.find(
            (provider) => provider.id === this.settings.default_provider_id,
          ) ?? this.settings.providers[0];
        if (typeof params.base_url === "string" && defaultProvider) {
          defaultProvider.base_url = params.base_url;
        }
        if (typeof params.model === "string" && defaultProvider) {
          defaultProvider.model = params.model;
          if (!defaultProvider.models.includes(params.model)) {
            defaultProvider.models = [params.model, ...defaultProvider.models];
          }
        }
        if (typeof params.temperature === "number" && defaultProvider) {
          defaultProvider.temperature = params.temperature;
        }
        if (typeof params.api_key === "string") {
          this.settings.api_key_present = params.api_key.length > 0;
          this.settings.api_key_source = params.api_key.length > 0 ? "demo" : "none";
          if (defaultProvider) {
            defaultProvider.api_key_present = params.api_key.length > 0;
            defaultProvider.api_key_source =
              params.api_key.length > 0 ? "demo" : "none";
          }
        }
        if (typeof params.default_workspace === "string") {
          this.settings.default_workspace = params.default_workspace;
        }
        if (typeof params.show_reasoning === "boolean") {
          this.settings.show_reasoning = params.show_reasoning;
        }
        if (params.langchain && typeof params.langchain === "object") {
          const patch = params.langchain as Record<string, unknown>;
          const current = this.settings.langchain;
          for (const key of ["stream_chunk_timeout", "timeout", "max_retries"] as const) {
            if (key in patch) {
              current[key] =
                typeof patch[key] === "number" && Number.isFinite(patch[key]) ? patch[key] : null;
            }
          }
          if ("stream_usage" in patch) {
            current.stream_usage =
              typeof patch.stream_usage === "boolean" ? patch.stream_usage : null;
          }
        }
        return this.emitSettingsChanged();
      }
      case "providers.list":
        return this.settings.providers;
      case "providers.create": {
        const name = String(params.name ?? "").trim();
        const baseUrl = String(params.base_url ?? "").trim();
        const model = String(params.model ?? "").trim();
        if (!name || !baseUrl || !model) {
          throw new Error("Provider name, Base URL and model are required");
        }
        const provider: Provider = {
          id: `p_${Date.now().toString(36)}`,
          name,
          base_url: baseUrl,
          model,
          models: [model, ...((params.models as string[] | undefined) ?? [])].filter(
            (item, index, list) => list.indexOf(item) === index,
          ),
        temperature: typeof params.temperature === "number" ? params.temperature : 0.2,
        max_output_tokens:
          typeof params.max_output_tokens === "number" ? params.max_output_tokens : 8192,
        max_context_tokens:
          typeof params.max_context_tokens === "number" ? params.max_context_tokens : 128000,
        supports_vision: params.supports_vision !== false,
          api_key_present: typeof params.api_key === "string" && params.api_key.length > 0,
          api_key_source:
            typeof params.api_key === "string" && params.api_key.length > 0 ? "demo" : "none",
          is_default: false,
          created_at: iso(),
          updated_at: iso(),
        };
        this.settings.providers = [...this.settings.providers, provider];
        return this.emitSettingsChanged();
      }
      case "providers.update": {
        const providerId = String(params.provider_id ?? "");
        const provider = this.providerById(providerId);
        if (typeof params.name === "string" && params.name.trim()) {
          provider.name = params.name.trim();
        }
        if (typeof params.base_url === "string" && params.base_url.trim()) {
          provider.base_url = params.base_url.trim();
        }
        if (typeof params.model === "string" && params.model.trim()) {
          provider.model = params.model.trim();
          if (!provider.models.includes(provider.model)) {
            provider.models = [provider.model, ...provider.models];
          }
        }
      if (typeof params.temperature === "number") provider.temperature = params.temperature;
      if (typeof params.max_output_tokens === "number") {
        provider.max_output_tokens = params.max_output_tokens;
      }
      if (typeof params.max_context_tokens === "number") {
        provider.max_context_tokens = params.max_context_tokens;
      }
        if (typeof params.supports_vision === "boolean") {
          provider.supports_vision = params.supports_vision;
        }
        if (typeof params.api_key === "string") {
          provider.api_key_present = params.api_key.length > 0;
          provider.api_key_source = params.api_key.length > 0 ? "demo" : "none";
        }
        provider.updated_at = iso();
        this.settings.providers = this.settings.providers.map((item) =>
          item.id === providerId ? provider : item,
        );
        return this.emitSettingsChanged();
      }
      case "providers.delete": {
        const providerId = String(params.provider_id ?? "");
        this.providerById(providerId);
        if (this.settings.providers.length <= 1) {
          throw new Error("At least one model provider must remain");
        }
        this.settings.providers = this.settings.providers.filter(
          (provider) => provider.id !== providerId,
        );
        if (this.settings.default_provider_id === providerId) {
          this.settings.default_provider_id = this.settings.providers[0].id;
        }
        this.sessions.forEach((session) => {
          if (session.provider_id === providerId) {
            session.provider_id = null;
            session.model = null;
          }
        });
        return this.emitSettingsChanged();
      }
      case "providers.set_default": {
        const provider = this.providerById(String(params.provider_id ?? ""));
        this.settings.default_provider_id = provider.id;
        return this.emitSettingsChanged();
      }
      case "providers.test": {
        const provider = this.providerById(String(params.provider_id ?? ""));
        await sleep(350);
        if (!provider.api_key_present) {
          return {
            ok: false,
            message: "提供商返回 HTTP 401，请检查 API Key",
            models: [],
          };
        }
        return {
          ok: true,
          message: `连接成功，发现 ${provider.models.length} 个模型`,
          models: provider.models,
          provider,
        };
      }
      case "sessions.list":
        return this.sessions
          .map(({ messages: _messages, ...meta }) => meta)
          .sort((a, b) => new Date(b.updated_at).getTime() - new Date(a.updated_at).getTime());
      case "sessions.create": {
        const now = iso();
        const provider =
          this.settings.providers.find(
            (item) => item.id === (params.provider_id ?? this.settings.default_provider_id),
          ) ?? this.settings.providers[0];
        const session: SessionSummary & { messages: ChatMessage[] } = {
          id: `demo-session-${++this.sessionSeq}`,
          title: typeof params.title === "string" ? params.title : "New chat",
          created_at: now,
          updated_at: now,
          preview: "",
          message_count: 0,
          workspace:
            typeof params.workspace === "string"
              ? params.workspace
              : this.settings.default_workspace ?? undefined,
          provider_id:
            typeof params.provider_id === "string" ? params.provider_id : provider?.id ?? null,
          model: typeof params.model === "string" ? params.model : provider?.model ?? null,
          reasoning_effort:
            typeof params.reasoning_effort === "string" ? params.reasoning_effort : "default",
          permission_mode:
            params.permission_mode === "view_only" || params.permission_mode === "full_access"
              ? params.permission_mode
              : "workspace_write",
          messages: [],
        };
        this.sessions.unshift(session);
        return clone(session);
      }
      case "sessions.update": {
        const session = this.findSession(String(params.session_id ?? ""));
        if (typeof params.title === "string" && params.title.trim()) {
          session.title = params.title.trim().slice(0, 120);
        }
        if (typeof params.workspace === "string") session.workspace = params.workspace;
        if ("provider_id" in params) {
          session.provider_id =
            typeof params.provider_id === "string" ? params.provider_id : null;
        }
        if ("model" in params) {
          session.model = typeof params.model === "string" ? params.model : null;
        }
        if ("reasoning_effort" in params) {
          session.reasoning_effort =
            typeof params.reasoning_effort === "string" ? params.reasoning_effort : "default";
        }
        if (
          params.permission_mode === "view_only" ||
          params.permission_mode === "workspace_write" ||
          params.permission_mode === "full_access"
        ) {
          session.permission_mode = params.permission_mode;
        }
        return clone(session);
      }
      case "sessions.get": {
        const session = this.findSession(String(params.session_id ?? ""));
        return clone(session);
      }
      case "sessions.delete": {
        const id = String(params.session_id ?? "");
        const before = this.sessions.length;
        this.sessions = this.sessions.filter((s) => s.id !== id);
        this.attachments.forEach((attachment, attachmentId) => {
          if (attachment.session_id === id) this.attachments.delete(attachmentId);
        });
        this.runs = this.runs.filter((run) => run.session_id !== id);
        return { deleted: this.sessions.length !== before };
      }
      case "chat.send": {
        const sessionId = String(params.session_id ?? "");
        const text = String(params.text ?? "").trim();
        const attachmentIds = Array.isArray(params.attachment_ids)
          ? params.attachment_ids.filter((item): item is string => typeof item === "string")
          : [];
        this.findSession(sessionId);
      if (!text && attachmentIds.length === 0) {
        throw new Error("session_id and either text or attachments are required");
      }
      if (this.activeSessionRuns.has(sessionId)) {
        throw new Error("This session already has an active run");
      }
      const runId = `demo-run-${++this.runSeq}`;
      this.activeSessionRuns.set(sessionId, runId);
      window.setTimeout(
        () => {
          void this.runDemoChat(runId, sessionId, text, attachmentIds)
            .catch((error) => {
              if (error instanceof DemoRunCancelledError) {
                return this.finishDemoCancelled(runId, sessionId);
              }
              console.error("Demo chat failed", error);
            })
            .finally(() => {
              this.cancelledRuns.delete(runId);
              if (this.activeSessionRuns.get(sessionId) === runId) {
                this.activeSessionRuns.delete(sessionId);
              }
            });
        },
        40,
      );
      return { run_id: runId, session_id: sessionId, accepted: true };
    }
    case "chat.cancel": {
      const sessionId = String(params.session_id ?? "");
      this.findSession(sessionId);
      const runId = this.activeSessionRuns.get(sessionId);
      if (!runId) return { session_id: sessionId, cancelled: false };
      this.cancelledRuns.add(runId);
      for (const [id, resolve] of [...this.pendingServer.entries()]) {
        if (this.pendingServerSessions.get(id) !== sessionId) continue;
        this.pendingServer.delete(id);
        this.pendingServerSessions.delete(id);
        resolve({ decision: "deny", answer: "（已终止）" });
      }
      return { session_id: sessionId, cancelled: true };
    }
      case "runs.list": {
        const sessionId = typeof params.session_id === "string" ? params.session_id : null;
        return this.runs
          .filter((r) => !sessionId || r.session_id === sessionId)
          .sort((a, b) => new Date(b.started_at).getTime() - new Date(a.started_at).getTime());
      }
      case "runs.get": {
        const run = this.runs.find((r) => r.id === params.run_id);
        if (!run) throw new Error("Run not found");
        return clone(run);
      }
      case "runs.delete": {
        const runId = String(params.run_id ?? "");
        const before = this.runs.length;
        this.runs = this.runs.filter((run) => run.id !== runId);
        return { deleted: this.runs.length !== before };
      }
      case "runs.clear": {
        const count = this.runs.length;
        this.runs = [];
        return { runs_deleted: count, audit_deleted: count };
      }
      case "diagnostics.export": {
        return {
          path: "C:\\Users\\demo\\AppData\\Roaming\\com.ccwerner.app\\data\\diagnostics\\exports\\ccwerner-diagnostics-demo.zip",
          bytes: 18432,
          file_count: 3,
        };
      }
      case "attachments.add": {
        const sessionId = String(params.session_id ?? "");
        this.findSession(sessionId);
        await sleep(120);
        const name = String(params.name ?? "attachment");
        const extension = name.includes(".") ? name.split(".").pop()?.toLowerCase() ?? "" : "";
        const kind: AttachmentMeta["kind"] =
          ["png", "jpg", "jpeg", "webp", "gif"].includes(extension)
            ? "image"
            : extension === "pdf"
              ? "pdf"
              : extension === "docx"
                ? "docx"
                : extension === "xlsx"
                  ? "xlsx"
                  : extension === "pptx"
                    ? "pptx"
                    : "text";
        const data = typeof params.data_base64 === "string" ? params.data_base64 : "";
        const size = data ? Math.max(1, Math.floor((data.length * 3) / 4)) : 1;
        const meta: AttachmentMeta = {
          id: `demo-attachment-${Date.now()}-${Math.floor(Math.random() * 1000)}`,
          name,
          mime:
            typeof params.mime_type === "string"
              ? params.mime_type
              : kind === "image"
                ? "image/png"
                : "text/plain",
          size,
          kind,
          text_chars: kind === "image" ? 0 : Math.min(size, 1000),
          session_id: sessionId,
          created_at: iso(),
        };
        this.attachments.set(meta.id, meta);
        return clone(meta);
      }
      case "attachments.remove": {
        const id = String(params.attachment_id ?? "");
        const removed = this.attachments.delete(id);
        return { removed };
      }
      case "extensions.list":
        return this.extensions.map((p) => this.extensionSummaryOf(p));
      case "extensions.list_skills":
        return this.extensions
          .filter((extension) => extension.has_skill)
          .map((extension): SkillSummary => {
            const source = extension.type === "skill" ? "local" : "plugin";
            const skillMarkdown = this.skillFiles.get(extension.id)?.["SKILL.md"] ?? "";
            const frontmatterName = /^---[\s\S]*?^name:\s*(.+)$/m
              .exec(skillMarkdown)?.[1]
              ?.trim();
            return {
              id: extension.id,
              name: source === "plugin" && frontmatterName ? frontmatterName : extension.name,
              description: extension.description,
              source,
              plugin_id: source === "plugin" ? extension.id : null,
              plugin_name: source === "plugin" ? extension.name : null,
              plugin_enabled: extension.enabled,
              editable: extension.type === "skill",
              extension: this.extensionSummaryOf(extension),
            };
          });
      case "extensions.inspect_skill": {
        const name = this.skillNameFromPath(String(params.path ?? ""));
        return {
          archive_sha256: "c4e0a1b2d3f4a5b6c7d8e9f0a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8a9b0",
          skills: [
            {
              id: this.slug(name),
              name,
              description: "从 AstrBot 原始 SKILL.md 压缩包导入的本地技能。",
              file_count: 2,
            },
          ],
        } satisfies SkillArchiveInspection;
      }
      case "extensions.install_skill": {
        await sleep(350);
        const name = this.skillNameFromPath(String(params.path ?? ""));
        const id = this.slug(name);
        const existing = this.extensions.filter((extension) => extension.id === id);
        if (existing.some((extension) => extension.type !== "skill")) {
          throw new Error(`Skill id '${id}' is already used by an installed plugin`);
        }
        this.extensions = this.extensions.filter((extension) => extension.id !== id);
        const extension = makeExtension({
          id,
          name,
          version: "1.0.0",
          description: "从 AstrBot 原始 SKILL.md 压缩包导入的本地技能。",
          type: "skill",
          enabled: true,
          permissions: [],
          tests: makeReport([{ name: "SKILL.md is present", status: "passed" }]),
          installedAt: iso(),
        });
        this.extensions.push(extension);
        this.skillFiles.set(id, {
          "SKILL.md": `---\nname: ${name}\ndescription: 从 AstrBot 原始 SKILL.md 压缩包导入的本地技能。\n---\n\n在这里编辑技能说明。\n`,
          "references/example.md": "# 示例资源\n\n可以在左侧文件树中继续编辑。\n",
        });
        await this.emit("extension.changed", { extension: clone(extension) });
        return { installed: [clone(extension)] };
      }
      case "extensions.skill_files": {
        const extension = this.findExtension(
          String(params.extension_id ?? ""),
          typeof params.version === "string" ? params.version : undefined,
        );
        if (!extension.has_skill) throw new Error("This extension does not provide a skill");
        const editable = extension.type === "skill";
        const files = this.skillFiles.get(extension.id) ?? {
          "SKILL.md": `# ${extension.name}\n\n${extension.description}\n`,
        };
        return Object.entries(files)
          .map(
            ([path, content]): SkillFileEntry => ({
              path,
              name: path.split("/").pop() || path,
              size: content.length,
              editable,
            }),
          )
          .sort((a, b) => a.path.localeCompare(b.path));
      }
      case "extensions.read_skill_file": {
        const extension = this.findExtension(
          String(params.extension_id ?? ""),
          typeof params.version === "string" ? params.version : undefined,
        );
        if (!extension.has_skill) throw new Error("This extension does not provide a skill");
        const path = String(params.path ?? "");
        const files = this.skillFiles.get(extension.id) ?? {};
        const content = files[path];
        if (content == null) throw new Error("Skill file is missing");
        return {
          path,
          content,
          size: content.length,
          editable: extension.type === "skill",
        } satisfies SkillFileContent;
      }
      case "extensions.write_skill_file": {
        const extension = this.findExtension(
          String(params.extension_id ?? ""),
          typeof params.version === "string" ? params.version : undefined,
        );
        if (extension.type !== "skill") {
          throw new Error("Skills provided by plugins are read-only");
        }
        const path = String(params.path ?? "");
        const files = this.skillFiles.get(extension.id) ?? {};
        if (!(path in files)) throw new Error("The skill editor only supports editing existing files");
        files[path] = String(params.content ?? "");
        this.skillFiles.set(extension.id, files);
        return clone(extension);
      }
      case "extensions.get": {
        const extension = this.findExtension(
          String(params.extension_id ?? ""),
          typeof params.version === "string" ? params.version : undefined,
        );
        return clone(extension);
      }
      case "extensions.inspect":
        return clone(this.inspectTemplate);
      case "extensions.install": {
        const granted = (params.granted_permissions ?? []) as { id: string; scope: string }[];
        const expected = this.inspectTemplate.permissions
          .map((p) => `${p.id}|${p.scope}`)
          .sort();
        const actual = granted.map((p) => `${p.id}|${p.scope}`).sort();
        if (JSON.stringify(expected) !== JSON.stringify(actual)) {
          throw new Error("Install consent must exactly match the declared permissions");
        }
        await sleep(1150);
        const extension = makeExtension({
          id: "research-brief",
          name: "Research Brief",
          version: "1.0.0",
          description: "Turn a research API response into a short, cited brief.",
      type: "plugin",
          enabled: true,
          permissions: [FS_READ, NET_HTTP],
          tools: [{ name: "fetch_summary", description: "Call the research API and return a normalized summary." }],
          tests: makeReport([
            { name: "skill and manifest are present", status: "passed" },
            { name: "fetch_summary normalizes a mocked response", status: "passed" },
          ]),
          installedAt: iso(),
        });
        this.extensions.push(extension);
        await this.emit("extension.changed", { extension: clone(extension) });
        return clone(extension);
      }
      case "extensions.enable": {
        const extension = this.findExtension(
          String(params.extension_id ?? ""),
          typeof params.version === "string" ? params.version : undefined,
        );
        if (extension.status === "failed") {
          throw new Error(`${extension.id}@${extension.version} failed its package tests`);
        }
        if (extension.status === "unverified" && !params.allow_unverified) {
          throw new Error(`${extension.id}@${extension.version} is unverified (no passing tests)`);
        }
        this.extensions.forEach((p) => {
          if (p.id === extension.id) p.enabled = false;
        });
        extension.enabled = true;
        await this.emit("extension.changed", { extension: clone(extension) });
        return clone(extension);
      }
      case "extensions.disable": {
        const extension = this.findExtension(
          String(params.extension_id ?? ""),
          typeof params.version === "string" ? params.version : undefined,
        );
        extension.enabled = false;
        await this.emit("extension.changed", { extension: clone(extension) });
        return clone(extension);
      }
      case "extensions.test": {
        const extension = this.findExtension(
          String(params.extension_id ?? ""),
          typeof params.version === "string" ? params.version : undefined,
        );
        await sleep(500);
        if (extension.status === "unverified") {
          extension.tests = makeReport([{ name: "skill structure is valid", status: "passed" }]);
          extension.test_status = "passed";
          extension.status = "verified";
          extension.verified = true;
          extension.test_passed = 1;
          extension.test_failed = 0;
          extension.has_tests = true;
        }
        await this.emit("extension.changed", { extension: clone(extension) });
        return clone(extension);
      }
      case "extensions.rollback": {
        const extension = this.findExtension(String(params.extension_id ?? ""));
        const versions = this.extensions
          .filter((p) => p.id === extension.id)
          .sort((a, b) => new Date(b.installed_at).getTime() - new Date(a.installed_at).getTime());
        if (versions.length < 2) throw new Error("No previously enabled version is installed");
        this.extensions.forEach((p) => {
          if (p.id === extension.id) p.enabled = false;
        });
        versions[1].enabled = true;
        return clone(versions[1]);
      }
      case "extensions.uninstall": {
        const extension = this.findExtension(
          String(params.extension_id ?? ""),
          typeof params.version === "string" ? params.version : undefined,
        );
        this.extensions = this.extensions.filter((p) => !(p.id === extension.id && p.version === extension.version));
        return clone({ ...extension, enabled: false });
      }
      case "extensions.grants":
        return [];
      case "extensions.revoke_grant":
        return { revoked: false };
      case "tools.list":
        return {
          core: [{ name: "read_file", source: "core" }],
          plugin: this.extensions
            .filter((p) => p.enabled)
            .flatMap((p) =>
              p.tools.map((t) => ({
                name: `${p.id}__${t.name}`,
                source: p.id,
                description: t.description,
              })),
            ),
        };
      default:
        throw new Error(`Unknown method: ${method}`);
    }
  }

  private extensionSummaryOf(extension: ExtensionDetail): ExtensionSummary {
    const { manifest: _manifest, tests: _tests, ...summary } = extension;
    return clone(summary);
  }

  private appendMessage(
    sessionId: string,
    role: "user" | "assistant",
    content: string,
    options: {
      attachments?: AttachmentMeta[];
      reasoning?: string;
      deliverables?: DeliverableMeta[];
    } = {},
  ) {
    const session = this.findSession(sessionId);
    const message: ChatMessage = {
      id: Date.now() + Math.floor(Math.random() * 1000),
      session_id: sessionId,
      role,
      content,
      reasoning_content: options.reasoning,
      attachments: options.attachments,
      deliverables: options.deliverables,
      created_at: iso(),
    };
    session.messages.push(message);
    session.updated_at = iso();
    session.preview =
      content.replace(/[#>*`]/g, "").replace(/\s+/g, " ").trim().slice(0, 120) ||
      options.attachments?.map((item) => item.name).join("、") ||
      "";
    session.message_count = session.messages.length;
    if (session.title === "New chat" && role === "user") {
      session.title =
        content.replace(/\s+/g, " ").trim().slice(0, 28) ||
        options.attachments?.map((item) => item.name).join("、").slice(0, 28) ||
        "New chat";
    }
    this.sessions = [session, ...this.sessions.filter((s) => s.id !== sessionId)];
  }

  private async finishDemoCancelled(runId: string, sessionId: string) {
    const run = this.runs.find((item) => item.id === runId);
    if (run) {
      run.status = "cancelled";
      run.finished_at = iso();
    }
    await this.emit("run.cancelled", {
      run_id: runId,
      session_id: sessionId,
      status: "cancelled",
      tool_calls: run?.tool_calls ?? 0,
    });
  }

  private async streamText(
    runId: string,
    sessionId: string,
    text: string,
    onComplete?: (full: string) => void,
  ): Promise<string> {
    let full = "";
    for (let i = 0; i < text.length; i += 5) {
      const delta = text.slice(i, i + 5);
      full += delta;
      await this.emit("message.delta", { run_id: runId, session_id: sessionId, delta });
      await this.demoSleep(runId, 14);
    }
    onComplete?.(full);
    return full;
  }

  private async runDemoChat(
    runId: string,
    sessionId: string,
    text: string,
    attachmentIds: string[] = [],
  ) {
    this.assertRunActive(runId);
    const run: RunRecord = {
      id: runId,
      session_id: sessionId,
      status: "running",
      started_at: iso(),
      tool_calls: 0,
      audit: [],
    };
    this.runs.unshift(run);
    const attachments = attachmentIds
      .map((id) => this.attachments.get(id))
      .filter((item): item is AttachmentMeta => Boolean(item));
    const userContent =
      text || `已发送附件：${attachments.map((item) => item.name).join("、")}`;
    this.appendMessage(sessionId, "user", userContent, { attachments });
    await this.emit("run.started", { run_id: runId, session_id: sessionId });
    await this.demoSleep(runId, 260);

    const reasoningText =
      "先判断请求类型，再决定是否需要调用工具或请求权限。所有有副作用的操作都应留下审计记录。";
    for (let index = 0; index < reasoningText.length; index += 8) {
      await this.emit("reasoning.delta", {
        run_id: runId,
        session_id: sessionId,
        delta: reasoningText.slice(index, index + 8),
      });
      await this.demoSleep(runId, 8);
    }

    const wantsNote = /笔记|note|保存|记录/.test(text.toLowerCase());
    const wantsShell = /命令|shell|测试|pytest|终端/.test(text.toLowerCase());
    const wantsQuestion = /问我|提问|question|澄清/.test(text.toLowerCase());
    let finalText: string;
    let segment: string;
    const runDeliverables: DeliverableMeta[] = [];

    if (wantsQuestion) {
      const answer = await this.requestFromServer("user.question", {
      session_id: sessionId,
      question: "你希望我把发布检查清单保存在哪个目录？",
      options: ["notes/", "docs/"],
    });
    this.assertRunActive(runId);
      const reply = String(answer.answer ?? "").trim() || "（没有填写）";
      segment = `收到，你的回答是 **${reply}**。\n\n在真实运行中，Agent 会等你回答后再继续，这次回答不会触发任何权限请求。`;
      finalText = segment;
    } else if (wantsNote || wantsShell) {
      const shellCall = wantsShell && !wantsNote;
      const toolCallId = `${runId}-tool-1`;
      const toolName = shellCall ? "run_shell" : "workspace-notes__create_note";
      const toolInput = shellCall
        ? { command: "python -m pytest -q", timeout_s: 60 }
        : { path: "notes/release-checklist.md", content: "# 发布检查清单\n" };
      run.tool_calls += 1;
      await this.emit("tool.started", {
        run_id: runId,
        session_id: sessionId,
        tool_call_id: toolCallId,
        name: toolName,
        input: toolInput,
      });
      const request: ApprovalRequestPayload = shellCall
        ? {
            session_id: sessionId,
            kind: "tool",
            permission: "shell.exec",
            scope: "workspace",
            risk: "high",
            reason: "Run a shell command in the agent workspace.",
            summary: "Run shell command in workspace: python -m pytest -q",
          }
        : {
            session_id: sessionId,
            kind: "plugin",
            extension_id: "workspace-notes",
            extension_version: "1.0.0",
            permission: "fs.write",
            scope: "workspace",
            risk: "medium",
            reason: "Save generated notes inside the current workspace.",
      summary: "Write workspace file: notes/release-checklist.md",
    };
    const answer = await this.requestFromServer("approval.request", request);
    this.assertRunActive(runId);
      const decision = String(answer.decision ?? "deny");
      const allowed = decision !== "deny";
      run.audit = run.audit ?? [];
      const auditDecision =
        decision === "allow_workspace"
          ? "allowed:workspace_always"
          : decision === "allow_session" && !shellCall
            ? "allowed:session"
            : allowed
              ? "allowed:once"
              : "denied";
      run.audit.push({
        ts: iso(),
        extension_id: shellCall ? null : "workspace-notes",
        extension_version: shellCall ? null : "1.0.0",
        permission: request.permission,
        scope: request.scope,
        decision: auditDecision,
        summary: request.summary,
      });
      if (!allowed) {
        await this.emit("tool.finished", {
          run_id: runId,
          session_id: sessionId,
          tool_call_id: toolCallId,
          name: toolName,
          output: JSON.stringify({ error: `Permission denied: ${request.permission}` }),
          is_error: true,
        });
        finalText = shellCall
          ? "这次命令没有执行：你拒绝了 `shell.exec` 权限请求。我没有尝试其他方式绕过审批。\n\n如果你希望我运行测试，可以在下一次请求时选择允许一次。"
          : "这次笔记没有保存：你拒绝了 `fs.write` 权限请求。原有内容没有被改动。\n\n你可以再次提出保存请求，并在权限 sheet 中选择允许方式。";
      } else {
        await this.demoSleep(runId, 420);
        await this.emit("tool.finished", {
          run_id: runId,
          session_id: sessionId,
          tool_call_id: toolCallId,
          name: toolName,
          output: shellCall
            ? JSON.stringify(
                { exit_code: 0, stdout: "20 passed in 1.84s", stderr: "", timed_out: false },
                null,
                2,
              )
            : JSON.stringify({ ok: true, path: "notes/release-checklist.md", bytes: 188 }, null, 2),
          is_error: false,
        });
        finalText = shellCall
          ? "命令已执行完成：`python -m pytest -q` 退出码为 0，结果是 `20 passed in 1.84s`。\n\n这次调用经过能力代理并留下了审计记录。"
          : "已通过 `workspace-notes__create_note` 保存笔记：`notes/release-checklist.md`。\n\n这次写入经过了能力代理；如果你选择的是「本会话允许」，后续同一会话里的写入不会再询问。";
        if (!shellCall) {
          runDeliverables.push({
            id: `${runId}-deliverable-1`,
            name: "release-checklist.md",
            path: "C:\\demo\\workspace\\notes\\release-checklist.md",
            kind: "text",
            size: 188,
            exists: true,
          });
        }
      }
      segment = finalText;
    } else if (/搜索|search|资料|最新/.test(text.toLowerCase())) {
      segment =
        "我会先搜索再回答，避免凭空猜测。\n\n> 当前是界面演示模式，真实的网页搜索会在桌面端由 `web_search` 工具完成，并在回答中附上来源链接。\n\n在真实运行中，这个请求会触发工具调用，结果会显示在回复上方的工具卡片里。";
      finalText = segment;
    } else if (attachments.length > 0) {
      segment = `已收到 ${attachments.length} 个附件：${attachments
        .map((item) => `**${item.name}**（${item.kind}）`)
        .join("、")}。\n\n当前是界面演示模式，未解析真实文件内容；桌面端会提取文本或把图片作为多模态内容发送给所选模型。`;
      finalText = segment;
    } else {
      segment = `收到你的请求：**${text.replace(/\s+/g, " ").trim().slice(0, 80)}**。\n\n这里是浏览器演示模式，用来展示 CCWerner 的界面与权限流程。真实桌面端会把这个请求交给 LangChain Agent，由模型选择工具并逐步执行。\n\n你可以试试：\n\n- 让我“把清单保存为笔记”，查看中等风险的 \`fs.write\` 审批 sheet\n- 让我“运行测试命令”，查看高风险的 \`shell.exec\` 审批 sheet\n- 到「技能」或「插件」页面安装一个带权限声明的 zip 包`;
      finalText = segment;
    }

    const full = await this.streamText(runId, sessionId, segment);
    this.assertRunActive(runId);
    this.appendMessage(sessionId, "assistant", full || finalText, {
      reasoning: reasoningText,
      deliverables: runDeliverables,
    });
    if (runDeliverables.length > 0) {
      await this.emit("deliverables.updated", {
        run_id: runId,
        session_id: sessionId,
        deliverables: runDeliverables,
      });
    }
    run.status = "completed";
    run.finished_at = iso();
    await this.emit("run.finished", {
      run_id: runId,
      session_id: sessionId,
      status: "completed",
      tool_calls: run.tool_calls,
    });
  }
}
