import { Menu } from "@base-ui/react/menu";
import {
  AlertTriangle,
  ArrowUp,
  Brain,
  Check,
  ChevronDown,
  Circle,
  Clock,
  Cpu,
  File,
  FileArchive,
  FileCode2,
  FileSpreadsheet,
  FileText,
  FolderOpen,
  Globe,
  Image as ImageIcon,
  LoaderCircle,
  NotebookPen,
  Paperclip,
  Presentation,
  Search,
  Shield,
  ShieldAlert,
  Square,
  Terminal,
  Unlock,
  Wrench,
  X,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { clsx } from "clsx";
import { toast } from "sonner";
import type {
  AttachmentMeta,
  ChatMessage,
  DeliverableKind,
  DeliverableMeta,
  LiveTurn,
  PermissionMode,
  Provider,
  QueuedMessage,
  SessionSummary,
  ToolCallView,
} from "../lib/types";
import { formatDuration, prettyJson } from "../lib/format";
import { isTauriRuntime } from "../lib/bridge";
import { BrandMark, MarkdownContent, Spinner } from "../components/ui";

interface ChatPageProps {
  messages: ChatMessage[];
  liveTurn: LiveTurn | null;
  activeSessionId: string | null;
  sessions: SessionSummary[];
  workspace?: string;
  providers: Provider[];
  providerId: string;
  modelName: string;
  reasoningEffort: string;
  reasoningOptions: string[];
  permissionMode: PermissionMode;
  pendingAttachments: AttachmentMeta[];
  queuedMessages: QueuedMessage[];
  showReasoning: boolean;
  busy: boolean;
  onSend: (text: string) => Promise<boolean>;
  onStop: () => Promise<void>;
  onOpenSkills: () => void;
  onModelChange: (providerId: string, model: string) => void | Promise<void>;
  onReasoningChange: (effort: string) => void | Promise<void>;
  onPermissionChange: (mode: PermissionMode) => void | Promise<void>;
  onWorkspaceChange: () => void | Promise<void>;
  onPickAttachments: () => void | Promise<void>;
  onRemoveAttachment: (attachmentId: string) => void | Promise<void>;
}

const SUGGESTIONS = [
  {
    icon: Search,
    title: "检查项目",
    text: "检查这个项目并告诉我如何运行测试",
  },
  {
    icon: NotebookPen,
    title: "保存笔记",
    text: "把上面的发布检查清单保存为笔记",
  },
  {
    icon: Terminal,
    title: "运行命令",
    text: "运行测试命令并告诉我结果",
  },
  {
    icon: Globe,
    title: "搜索资料",
    text: "搜索 LangChain 最新动态并给出处",
  },
];

const REASONING_LABELS: Record<string, string> = {
  default: "默认（不发送等级参数）",
  none: "关闭",
  low: "低",
  medium: "中",
  high: "高",
  xhigh: "极高",
};

const PERMISSION_OPTIONS: {
  value: PermissionMode;
  label: string;
  description: string;
  icon: typeof Shield;
}[] = [
  {
    value: "view_only",
    label: "仅可查看",
    description: "只读文件、搜索与网页 GET；禁止修改文件、Shell、Python 和写入能力。",
    icon: Shield,
  },
  {
    value: "workspace_write",
    label: "工作区内修改",
    description: "可写当前工作区；Shell / Python 逐次确认，且不是操作系统沙箱。",
    icon: ShieldAlert,
  },
  {
    value: "full_access",
    label: "完全权限",
    description:
      "内置文件工具可访问工作区外路径；这不是系统沙箱，Shell/Python 仍逐次确认，插件声明范围不会扩大。",
    icon: Unlock,
  },
];

function permissionMeta(mode: PermissionMode) {
  return PERMISSION_OPTIONS.find((option) => option.value === mode) ?? PERMISSION_OPTIONS[1];
}

function toolIcon(name: string) {
  if (/shell|python|exec|terminal/.test(name)) return Terminal;
  if (/http|web|search|fetch/.test(name)) return Globe;
  if (/file|note|skill|read|write/.test(name)) return FileText;
  return Wrench;
}

function formatBytes(size: number): string {
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / (1024 * 1024)).toFixed(1)} MB`;
}

function attachmentIcon(kind: AttachmentMeta["kind"]) {
  if (kind === "image") return ImageIcon;
  if (kind === "xlsx") return FileSpreadsheet;
  if (kind === "pptx") return Presentation;
  if (kind === "text") return FileText;
  if (kind === "pdf" || kind === "docx") return FileText;
  return File;
}

function deliverableIcon(kind: DeliverableKind) {
  if (kind === "image") return ImageIcon;
  if (kind === "xlsx") return FileSpreadsheet;
  if (kind === "pptx") return Presentation;
  if (kind === "pdf" || kind === "docx" || kind === "text") return FileText;
  if (kind === "archive") return FileArchive;
  if (kind === "code") return FileCode2;
  return File;
}

async function openDeliverable(deliverable: DeliverableMeta): Promise<void> {
  if (deliverable.exists === false) return;
  if (!isTauriRuntime()) {
    toast.info("演示模式不能打开本地文件");
    return;
  }
  try {
    const { invoke } = await import("@tauri-apps/api/core");
    await invoke("open_local_file", { path: deliverable.path });
  } catch (error) {
    toast.error("无法打开文件", {
      description: error instanceof Error ? error.message : String(error),
    });
  }
}

function DeliverableGroup({ deliverables }: { deliverables: DeliverableMeta[] }) {
  if (deliverables.length === 0) return null;
  return (
    <section className="deliverables" aria-label="交付物">
      <div className="deliverables-title">交付物</div>
      <div className="deliverable-list">
        {deliverables.map((item) => {
          const Icon = deliverableIcon(item.kind);
          const missing = item.exists === false;
          return (
            <button
              key={item.id}
              type="button"
              className={clsx("deliverable-card", missing && "is-missing")}
              title={missing ? "文件已不存在" : item.path}
              aria-label={missing ? `${item.name}（文件已不存在）` : `打开 ${item.name}`}
              disabled={missing}
              onClick={() => void openDeliverable(item)}
            >
              <span className="deliverable-icon">
                <Icon size={18} strokeWidth={1.75} aria-hidden="true" />
              </span>
              <span className="deliverable-name">{item.name}</span>
              <span className="deliverable-meta">
                {missing ? "文件已不存在" : formatBytes(item.size)}
              </span>
            </button>
          );
        })}
      </div>
    </section>
  );
}

function AttachmentChips({
  attachments,
  onRemove,
  compact = false,
}: {
  attachments: AttachmentMeta[];
  onRemove?: (id: string) => void;
  compact?: boolean;
}) {
  if (attachments.length === 0) return null;
  return (
    <div className={clsx("attachment-chips", compact && "attachment-chips-compact")}>
      {attachments.map((attachment) => {
        const Icon = attachmentIcon(attachment.kind);
        return (
          <span key={attachment.id} className="attachment-chip" title={attachment.name}>
            <Icon size={14} aria-hidden="true" />
            <span className="attachment-chip-main">
              <span className="attachment-chip-name">{attachment.name}</span>
              <span className="attachment-chip-meta">{formatBytes(attachment.size)}</span>
            </span>
            {onRemove && (
              <button
                type="button"
                className="attachment-chip-remove"
                aria-label={`移除附件 ${attachment.name}`}
                title="移除附件"
                onClick={() => onRemove(attachment.id)}
              >
                <X size={12} />
              </button>
            )}
          </span>
        );
      })}
    </div>
  );
}

function ToolCallCard({ call }: { call: ToolCallView }) {
  const Icon = toolIcon(call.name);
  return (
    <details className={clsx("tool-call-card", `tool-${call.status}`)}>
      <summary>
        <span className="tool-card-icon">
          <Icon size={15} strokeWidth={1.9} />
        </span>
        <span className="tool-card-name">{call.name}</span>
        <span className="tool-card-status">
          {call.status === "running" && (
            <LoaderCircle size={14} className="spin" aria-label="调用中" />
          )}
          {call.status === "done" && <Check size={14} aria-label="已完成" />}
          {call.status === "error" && <AlertTriangle size={14} aria-label="失败" />}
          <span>
            {call.status === "running" ? "调用中" : call.status === "done" ? "已完成" : "失败"}
          </span>
          {call.duration_ms != null && (
            <span className="tool-card-duration">{formatDuration(call.duration_ms)}</span>
          )}
          {call.error_code && <code className="tool-card-error-code">{call.error_code}</code>}
        </span>
        <ChevronDown size={15} className="tool-card-chevron" aria-hidden="true" />
      </summary>
      <div className="tool-card-body">
        {call.input != null && (
          <div className="tool-card-block">
            <span className="tool-card-label">输入</span>
            <pre>{prettyJson(call.input)}</pre>
          </div>
        )}
        {call.output && (
          <div className="tool-card-block">
            <span className="tool-card-label">输出</span>
            <pre>{call.output}</pre>
          </div>
        )}
      </div>
    </details>
  );
}

function AssistantHeading() {
  return (
    <div className="assistant-heading">
      <BrandMark size={20} />
      <span>CCWerner</span>
    </div>
  );
}

function TypingIndicator() {
  return (
    <div className="typing-indicator" role="status" aria-label="正在生成回复">
      <span />
      <span />
      <span />
    </div>
  );
}

function ReasoningBlock({ text, streaming = false }: { text: string; streaming?: boolean }) {
  if (!text.trim()) return null;
  return (
    <details className={clsx("reasoning-block", streaming && "is-streaming")} open={streaming || undefined}>
      <summary className="reasoning-summary">
        <Brain size={14} aria-hidden="true" />
        <span>思考过程</span>
        {streaming && <LoaderCircle size={12} className="spin" aria-label="正在思考" />}
        <ChevronDown size={14} className="reasoning-chevron" aria-hidden="true" />
      </summary>
      <div className="reasoning-body">
        <MarkdownContent>{text}</MarkdownContent>
      </div>
    </details>
  );
}

function ModelMenu({
  providers,
  providerId,
  modelName,
  reasoningEffort,
  reasoningOptions,
  locked,
  onModelChange,
  onReasoningChange,
}: {
  providers: Provider[];
  providerId: string;
  modelName: string;
  reasoningEffort: string;
  reasoningOptions: string[];
  locked: boolean;
  onModelChange: (providerId: string, model: string) => void;
  onReasoningChange: (effort: string) => void;
}) {
  const activeProvider =
    providers.find((provider) => provider.id === providerId) ??
    providers.find((provider) => provider.is_default) ??
    providers[0];
  const selectedValue = `${activeProvider?.id ?? ""}::${modelName}`;
  const reasoningValue = reasoningOptions.includes(reasoningEffort) ? reasoningEffort : "default";
  return (
    <Menu.Root>
      <Menu.Trigger
        className="composer-pill composer-model-pill"
        disabled={locked}
        title={activeProvider ? `${activeProvider.name} · ${modelName}` : "选择模型"}
      >
        <span className="composer-pill-text">{modelName || "选择模型"}</span>
        <ChevronDown size={14} aria-hidden="true" />
      </Menu.Trigger>
      <Menu.Portal>
        <Menu.Positioner side="top" align="end" sideOffset={8} className="menu-positioner">
          <Menu.Popup className="menu-popup model-menu">
            <div className="menu-heading">模型</div>
            <Menu.RadioGroup
              value={selectedValue}
              onValueChange={(next) => {
                const value = String(next ?? "");
                const separator = value.indexOf("::");
                if (separator < 0) return;
                onModelChange(value.slice(0, separator), value.slice(separator + 2));
              }}
            >
              {providers.map((provider) => {
                const models = Array.from(
                  new Set([
                    ...(provider.id === activeProvider?.id && modelName ? [modelName] : []),
                    provider.model,
                    ...(provider.models ?? []),
                  ].filter(Boolean)),
                );
                return (
                  <div key={provider.id} className="menu-group">
                    <div className="menu-group-label">
                      {provider.name}
                      {provider.is_default && <span className="menu-group-badge">默认</span>}
                    </div>
                    {models.map((model) => (
                      <Menu.RadioItem
                        key={`${provider.id}::${model}`}
                        value={`${provider.id}::${model}`}
                        className="menu-radio-item"
                        closeOnClick
                      >
                        <Menu.RadioItemIndicator className="menu-radio-indicator">
                          <Check size={13} />
                        </Menu.RadioItemIndicator>
                        <span className="menu-radio-label">{model}</span>
                      </Menu.RadioItem>
                    ))}
                  </div>
                );
              })}
            </Menu.RadioGroup>
            <Menu.Separator className="menu-separator" />
            <div className="menu-heading">推理等级</div>
            <Menu.RadioGroup
              value={reasoningValue}
              onValueChange={(next) => onReasoningChange(String(next ?? "default"))}
            >
              {reasoningOptions.map((option) => (
                <Menu.RadioItem
                  key={option}
                  value={option}
                  className="menu-radio-item"
                  closeOnClick
                >
                  <Menu.RadioItemIndicator className="menu-radio-indicator">
                    <Check size={13} />
                  </Menu.RadioItemIndicator>
                  <span className="menu-radio-label">
                    {REASONING_LABELS[option] ?? option}
                  </span>
                </Menu.RadioItem>
              ))}
            </Menu.RadioGroup>
          </Menu.Popup>
        </Menu.Positioner>
      </Menu.Portal>
    </Menu.Root>
  );
}

function PermissionMenu({
  permissionMode,
  locked,
  onPermissionChange,
}: {
  permissionMode: PermissionMode;
  locked: boolean;
  onPermissionChange: (mode: PermissionMode) => void;
}) {
  const meta = permissionMeta(permissionMode);
  const Icon = meta.icon;
  return (
    <Menu.Root>
      <Menu.Trigger
        className={clsx(
          "composer-pill",
          permissionMode === "full_access" && "composer-pill-danger",
        )}
        disabled={locked}
        title={meta.description}
      >
        <Icon size={14} aria-hidden="true" />
        <span className="composer-pill-text">{meta.label}</span>
        <ChevronDown size={14} aria-hidden="true" />
      </Menu.Trigger>
      <Menu.Portal>
        <Menu.Positioner side="top" align="start" sideOffset={8} className="menu-positioner">
          <Menu.Popup className="menu-popup permission-menu">
            <div className="menu-heading">会话权限</div>
            <Menu.RadioGroup
              value={permissionMode}
              onValueChange={(next) => {
                if (next) onPermissionChange(next as PermissionMode);
              }}
            >
              {PERMISSION_OPTIONS.map((option) => {
                const OptionIcon = option.icon;
                return (
                  <Menu.RadioItem
                    key={option.value}
                    value={option.value}
                    className="menu-radio-item menu-radio-item-rich"
                    closeOnClick
                  >
                    <Menu.RadioItemIndicator className="menu-radio-indicator">
                      <Check size={13} />
                    </Menu.RadioItemIndicator>
                    <span className="menu-radio-main">
                      <span className="menu-radio-title">
                        <OptionIcon size={14} aria-hidden="true" />
                        {option.label}
                      </span>
                      <span className="menu-radio-description">{option.description}</span>
                    </span>
                  </Menu.RadioItem>
                );
              })}
            </Menu.RadioGroup>
          </Menu.Popup>
        </Menu.Positioner>
      </Menu.Portal>
    </Menu.Root>
  );
}

function Composer({
  busy,
  attachments,
  providers,
  providerId,
  modelName,
  reasoningEffort,
  reasoningOptions,
  permissionMode,
  workspace,
  onSend,
  onStop,
  onModelChange,
  onReasoningChange,
  onPermissionChange,
  onWorkspaceChange,
  onPickAttachments,
  onRemoveAttachment,
}: {
  busy: boolean;
  attachments: AttachmentMeta[];
  providers: Provider[];
  providerId: string;
  modelName: string;
  reasoningEffort: string;
  reasoningOptions: string[];
  permissionMode: PermissionMode;
  workspace?: string;
  onSend: (text: string) => Promise<boolean>;
  onStop: () => void | Promise<void>;
  onModelChange: (providerId: string, model: string) => void;
  onReasoningChange: (effort: string) => void;
  onPermissionChange: (mode: PermissionMode) => void;
  onWorkspaceChange: () => void;
  onPickAttachments: () => void;
  onRemoveAttachment: (attachmentId: string) => void;
}) {
  const [value, setValue] = useState("");
  const [sending, setSending] = useState(false);
  const [stopping, setStopping] = useState(false);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const controlsDisabled = busy || sending;
  const inputDisabled = sending;
  const hasDraft = Boolean(value.trim() || attachments.length > 0);

  useEffect(() => {
    if (!busy) setStopping(false);
  }, [busy]);

  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 168)}px`;
  }, [value]);

  const submit = async () => {
    const text = value.trim();
    if (inputDisabled || (!text && attachments.length === 0)) return;
    setSending(true);
    try {
      const accepted = await onSend(text);
      if (accepted) setValue("");
    } finally {
      setSending(false);
    }
  };

  const stop = async () => {
    if (stopping) return;
    setStopping(true);
    try {
      await onStop();
    } finally {
      setStopping(false);
    }
  };

  return (
    <div className="composer">
      <AttachmentChips attachments={attachments} onRemove={onRemoveAttachment} compact />
      <textarea
        ref={textareaRef}
        className="composer-input"
        value={value}
        rows={1}
        placeholder={busy ? "当前回复进行中，可继续输入并插入消息…" : "给 CCWerner 发消息"}
        aria-label="消息内容"
        onChange={(event) => setValue(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
            event.preventDefault();
            void submit();
          }
        }}
        disabled={inputDisabled}
      />
      <div className="composer-bar">
        <button
          type="button"
          className="composer-icon-button"
          onClick={onPickAttachments}
          disabled={inputDisabled}
          aria-label="添加附件"
          title="添加图片、文本/代码、PDF 或 Office 文档"
        >
          <Paperclip size={17} />
        </button>
        <PermissionMenu
          permissionMode={permissionMode}
          locked={controlsDisabled}
          onPermissionChange={onPermissionChange}
        />
        <button
          type="button"
          className="composer-pill composer-workspace"
          onClick={onWorkspaceChange}
          disabled={controlsDisabled}
          title={workspace ? `工作区：${workspace}` : "选择工作区"}
        >
          <FolderOpen size={14} aria-hidden="true" />
          <span className="composer-pill-text">
            {workspace ? workspace.split(/[\\/]/).filter(Boolean).pop() || workspace : "工作区"}
          </span>
        </button>
        <span className="composer-spacer" />
        <ModelMenu
          providers={providers}
          providerId={providerId}
          modelName={modelName}
          reasoningEffort={reasoningEffort}
          reasoningOptions={reasoningOptions}
          locked={controlsDisabled}
          onModelChange={onModelChange}
          onReasoningChange={onReasoningChange}
        />
        {busy && (
          <button
            type="button"
            className="composer-stop"
            disabled={stopping}
            aria-label="终止对话"
            title="终止当前生成"
            onClick={() => void stop()}
          >
            {stopping ? (
              <Spinner size={15} />
            ) : (
              <Square size={13} strokeWidth={2.2} fill="currentColor" />
            )}
          </button>
        )}
        {(!busy || hasDraft) && (
          <button
            type="button"
            className="composer-send"
            disabled={inputDisabled || !hasDraft}
            aria-label={busy ? "插入消息" : "发送消息"}
            title={busy ? "插入消息（当前回复结束后发送）(Enter)" : "发送 (Enter)"}
            onClick={() => void submit()}
          >
            <ArrowUp size={18} strokeWidth={2.4} />
          </button>
        )}
      </div>
    </div>
  );
}

export function ChatPage({
  messages,
  liveTurn,
  activeSessionId,
  sessions,
  workspace,
  providers,
  providerId,
  modelName,
  reasoningEffort,
  reasoningOptions,
  permissionMode,
  pendingAttachments,
  queuedMessages,
  showReasoning,
  busy,
  onSend,
  onStop,
  onOpenSkills,
  onModelChange,
  onReasoningChange,
  onPermissionChange,
  onWorkspaceChange,
  onPickAttachments,
  onRemoveAttachment,
}: ChatPageProps) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const stickToBottomRef = useRef(true);
  const session = sessions.find((item) => item.id === activeSessionId);
  const storedLive = liveTurn && liveTurn.sessionId === activeSessionId ? liveTurn : null;
  // Once the same run's assistant message is persisted, the normal message
  // list is authoritative and the live overlay must not duplicate it.
  const liveAlreadyPersisted = Boolean(
    storedLive?.runId &&
      messages.some(
        (message) =>
          message.role === "assistant" && message.run_id === storedLive.runId,
      ),
  );
  const visibleLive = liveAlreadyPersisted ? null : storedLive;
  const liveUserAlreadyPersisted = Boolean(
    visibleLive?.runId &&
      messages.some(
        (message) => message.role === "user" && message.run_id === visibleLive.runId,
      ),
  );
  const hasConversation = Boolean(activeSessionId) || messages.length > 0;

  const streamTick = visibleLive?.assistantText.length ?? 0;
  const reasoningTick = visibleLive?.reasoningText.length ?? 0;
  const toolTick = visibleLive?.toolCalls.length ?? 0;
  const deliverableTick = visibleLive?.deliverables.length ?? 0;
  const liveTurnKey = visibleLive
    ? `${visibleLive.sessionId}:${visibleLive.startedAt}`
    : "";

  const scrollToBottom = () => {
    if (!stickToBottomRef.current) return;
    const el = scrollRef.current;
    if (!el) return;
    if (el.scrollHeight - el.scrollTop - el.clientHeight <= 8) return;
    el.scrollTop = el.scrollHeight;
  };

  useEffect(() => {
    stickToBottomRef.current = true;
  }, [activeSessionId]);

  useEffect(() => {
    if (!liveTurnKey) return;
    stickToBottomRef.current = true;
    const el = scrollRef.current;
    if (!el) return;
    el.scrollTop = el.scrollHeight;
  }, [liveTurnKey]);

  useEffect(() => {
    scrollToBottom();
  }, [
    messages,
    activeSessionId,
    streamTick,
    reasoningTick,
    toolTick,
    deliverableTick,
    visibleLive?.status,
    liveTurnKey,
  ]);

  const handleScroll = () => {
    const el = scrollRef.current;
    if (!el) return;
    const distance = el.scrollHeight - el.scrollTop - el.clientHeight;
    stickToBottomRef.current = distance < 96;
  };

  return (
    <section className="chat-page" aria-label="对话">
      <header className="chat-topbar">
        <div className="chat-topbar-title">
          <span className="chat-title">{session?.title || "新对话"}</span>
          {modelName && <span className="chat-model">{modelName}</span>}
        </div>
        <div className="chat-topbar-actions">
          {busy && (
            <span className="working-pill" role="status">
              <Spinner size={13} />
              工作中
            </span>
          )}
          {workspace && (
            <button
              type="button"
              className="workspace-chip workspace-chip-button"
              title={`工作区：${workspace}`}
              disabled={busy}
              onClick={onWorkspaceChange}
            >
              <FolderOpen size={13} aria-hidden="true" />
              <span>{workspace}</span>
            </button>
          )}
        </div>
      </header>

      {!hasConversation ? (
        <div className="chat-welcome">
          <div className="welcome-mark">
            <BrandMark size={54} />
          </div>
          <h1>今天想完成什么？</h1>
          <p className="welcome-copy">
            CCWerner 会在当前工作区里读写文件、执行命令，并加载你启用的技能、调用插件。
          </p>
          {workspace && (
            <button
              type="button"
              className="workspace-chip workspace-chip-button"
              title={`工作区：${workspace}`}
              disabled={busy}
              onClick={onWorkspaceChange}
            >
              <span className="workspace-chip-dot" />
              <span>{workspace}</span>
            </button>
          )}
          <div className="suggestion-grid">
            {SUGGESTIONS.map((item) => {
              const Icon = item.icon;
              return (
                <button
                  key={item.title}
                  type="button"
                  className="suggestion-card"
                  disabled={busy}
                  onClick={() => void onSend(item.text)}
                >
                  <span className="suggestion-icon">
                    <Icon size={18} strokeWidth={1.8} />
                  </span>
                  <span className="suggestion-text">
                    <span className="suggestion-title">{item.title}</span>
                    <span className="suggestion-desc">{item.text}</span>
                  </span>
                </button>
              );
            })}
          </div>
          <button type="button" className="text-link welcome-skills-link" onClick={onOpenSkills}>
            管理技能与插件
            <span aria-hidden="true">→</span>
          </button>
        </div>
      ) : (
        <div className="chat-scroll" ref={scrollRef} onScroll={handleScroll}>
          <div className="chat-thread">
            {messages.map((message) =>
              message.role === "user" ? (
                <div key={message.id} className="message-row message-user">
                  <div className="user-bubble-group">
                    {message.content && <div className="user-bubble">{message.content}</div>}
                    <AttachmentChips attachments={message.attachments ?? []} />
                  </div>
                </div>
              ) : (
                <article key={message.id} className="assistant-message">
                  <AssistantHeading />
                  {showReasoning && (
                    <ReasoningBlock text={message.reasoning_content ?? ""} />
                  )}
                  <MarkdownContent>{message.content}</MarkdownContent>
                  <DeliverableGroup deliverables={message.deliverables ?? []} />
                </article>
              ),
            )}

            {visibleLive && (
              <>
                {!liveUserAlreadyPersisted && (
                  <div className="message-row message-user">
                    <div className="user-bubble-group">
                      {visibleLive.userText && (
                        <div className="user-bubble">{visibleLive.userText}</div>
                      )}
                      <AttachmentChips attachments={visibleLive.attachments ?? []} />
                    </div>
                  </div>
                )}
                <article className="assistant-message" aria-live="polite">
                  <AssistantHeading />
                  {visibleLive.toolCalls.length > 0 && (
                    <div className="tool-call-list">
                      {visibleLive.toolCalls.map((call) => (
                        <ToolCallCard key={call.id} call={call} />
                      ))}
                    </div>
                  )}
                  {visibleLive.gpuStatus && (
                    <div className="gpu-status" role="status">
                      <Cpu size={15} aria-hidden="true" />
                      <span>{visibleLive.gpuStatus}</span>
                    </div>
                  )}
                  {showReasoning && (
                    <ReasoningBlock
                      text={visibleLive.reasoningText}
                      streaming={visibleLive.status === "running"}
                    />
                  )}
                  {visibleLive.assistantText && (
                    <MarkdownContent>{visibleLive.assistantText}</MarkdownContent>
                  )}
                  {visibleLive.status === "running" && !visibleLive.assistantText && (
                    <TypingIndicator />
                  )}
                  {visibleLive.status === "running" && visibleLive.assistantText && (
                    <div className="stream-hint">
                      <span className="stream-dot" />
                      正在继续生成
                    </div>
                  )}
                  {visibleLive.status === "failed" && (
                    <div className="run-error-card" role="alert">
                      <AlertTriangle size={16} />
                      <div>
                        <strong>这次运行没有完成</strong>
                        <p>{visibleLive.error || "发生了未知错误。"}</p>
                      </div>
                    </div>
                  )}
                  {visibleLive.status === "cancelled" && (
                    <div className="run-cancelled-card" role="status">
                      <Square size={13} fill="currentColor" />
                      <div>
                        <strong>已终止当前生成</strong>
                        <p>已保留已生成的内容，可以继续发送消息。</p>
                      </div>
                    </div>
                  )}
                  <DeliverableGroup deliverables={visibleLive.deliverables ?? []} />
                </article>
              </>
            )}

            {queuedMessages.map((item) => (
              <div key={item.id} className="message-row message-user message-queued">
                <div className="user-bubble-group">
                  {item.text && <div className="user-bubble">{item.text}</div>}
                  <AttachmentChips attachments={item.attachments} />
                  <span className="queued-hint">
                    <Clock size={11} />
                    已插入 · 等待当前回复结束
                  </span>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      <div className="composer-wrap">
        {permissionMode === "full_access" && (
          <div className="full-access-warning" role="status">
            <ShieldAlert size={15} aria-hidden="true" />
            <span>
              完全权限：内置文件工具可访问工作区外，但这不是操作系统沙箱；Shell/Python 每次仍需逐次确认，插件声明范围不会被扩大。
            </span>
          </div>
        )}
        <Composer
          busy={busy}
          attachments={pendingAttachments}
          providers={providers}
          providerId={providerId}
          modelName={modelName}
          reasoningEffort={reasoningEffort}
          reasoningOptions={reasoningOptions}
          permissionMode={permissionMode}
          workspace={workspace}
          onSend={onSend}
          onStop={onStop}
          onModelChange={onModelChange}
          onReasoningChange={onReasoningChange}
          onPermissionChange={onPermissionChange}
          onWorkspaceChange={onWorkspaceChange}
          onPickAttachments={onPickAttachments}
          onRemoveAttachment={onRemoveAttachment}
        />
        <div className="composer-hint">
          <Circle size={7} fill="currentColor" strokeWidth={0} aria-hidden="true" />
          {busy
            ? "Enter 插入消息（本轮结束后发送） · 点击方形按钮终止当前生成"
            : "Enter 发送 · Shift + Enter 换行"}
        </div>
      </div>
    </section>
  );
}
