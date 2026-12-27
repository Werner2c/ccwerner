import {
  BookOpen,
  Check,
  History,
  MessageSquareText,
  PanelLeftClose,
  PanelLeftOpen,
  Pencil,
  Plus,
  Puzzle,
  Settings,
  Trash2,
  X,
  type LucideIcon,
} from "lucide-react";
import { useState, type FormEvent } from "react";
import { clsx } from "clsx";
import type { AppView, SessionSummary } from "../lib/types";
import type { BridgeMode } from "../lib/bridge";
import { BrandMark } from "./ui";

interface SidebarProps {
  collapsed: boolean;
  onToggleCollapsed: () => void;
  view: AppView;
  onNavigate: (view: AppView) => void;
  sessions: SessionSummary[];
  activeSessionId: string | null;
  onSelectSession: (id: string) => void;
  onNewChat: () => void;
  onRenameSession: (id: string, title: string) => Promise<boolean>;
  onRequestDeleteSession: (session: SessionSummary) => void;
  runningSessionIds: ReadonlySet<string>;
  mode: BridgeMode;
  connected: boolean;
}

const NAV_ITEMS: { view: Exclude<AppView, "chat">; label: string; icon: LucideIcon }[] = [
  { view: "skills", label: "技能", icon: BookOpen },
  { view: "plugins", label: "插件", icon: Puzzle },
  { view: "runs", label: "运行记录", icon: History },
  { view: "settings", label: "设置", icon: Settings },
];

export function Sidebar({
  collapsed,
  onToggleCollapsed,
  view,
  onNavigate,
  sessions,
  activeSessionId,
  onSelectSession,
  onNewChat,
  onRenameSession,
  onRequestDeleteSession,
  runningSessionIds,
  mode,
  connected,
}: SidebarProps) {
  const [editingId, setEditingId] = useState<string | null>(null);
  const [draftTitle, setDraftTitle] = useState("");
  const [savingRename, setSavingRename] = useState(false);

  const startRename = (session: SessionSummary) => {
    setEditingId(session.id);
    setDraftTitle(session.title);
  };

  const submitRename = async (event: FormEvent, sessionId: string) => {
    event.preventDefault();
    const title = draftTitle.trim();
    if (!title) return;
    setSavingRename(true);
    try {
      if (await onRenameSession(sessionId, title)) {
        setEditingId(null);
      }
    } finally {
      setSavingRename(false);
    }
  };

  return (
    <aside className={clsx("sidebar", collapsed && "is-collapsed")} aria-label="主导航">
      <div className="sidebar-brand-row">
        <div className="sidebar-brand">
          <BrandMark size={34} />
          <span className="sidebar-brand-name">CCWerner</span>
        </div>
        <button
          type="button"
          className="sidebar-collapse"
          onClick={onToggleCollapsed}
          aria-label={collapsed ? "展开侧边栏" : "收起侧边栏"}
          title={collapsed ? "展开侧边栏" : "收起侧边栏"}
        >
          {collapsed ? <PanelLeftOpen size={18} /> : <PanelLeftClose size={18} />}
        </button>
      </div>

      <button
        type="button"
        className="new-chat-button"
        onClick={onNewChat}
        title="新对话"
        aria-label="新对话"
      >
        <Plus size={17} strokeWidth={2.2} />
        <span className="sidebar-label">新对话</span>
      </button>

      <div className="sidebar-sessions" aria-label="会话列表">
        <div className="sidebar-section-title">会话</div>
        <div className="session-list">
          {sessions.length === 0 && <div className="sidebar-empty">还没有会话</div>}
          {sessions.map((session) => {
            const active = view === "chat" && activeSessionId === session.id;
            const editing = editingId === session.id;
            return (
              <div
                key={session.id}
                className={clsx("session-item", active && "is-active", editing && "is-editing")}
              >
                {editing ? (
                  <form
                    className="session-rename-form"
                    onSubmit={(event) => void submitRename(event, session.id)}
                  >
                    <input
                      className="session-rename-input"
                      value={draftTitle}
                      onChange={(event) => setDraftTitle(event.target.value)}
                      onFocus={(event) => event.target.select()}
                      onKeyDown={(event) => {
                        if (event.key === "Escape") {
                          event.preventDefault();
                          setEditingId(null);
                        }
                      }}
                      maxLength={120}
                      aria-label="会话标题"
                      autoFocus
                      disabled={savingRename}
                    />
                    <button
                      type="submit"
                      className="session-inline-action"
                      aria-label="保存会话标题"
                      title="保存"
                      disabled={savingRename || !draftTitle.trim()}
                    >
                      <Check size={14} />
                    </button>
                    <button
                      type="button"
                      className="session-inline-action"
                      aria-label="取消重命名"
                      title="取消"
                      onClick={() => setEditingId(null)}
                      disabled={savingRename}
                    >
                      <X size={14} />
                    </button>
                  </form>
                ) : (
                  <>
                    <button
                      type="button"
                      className="session-item-main"
                      onClick={() => onSelectSession(session.id)}
                      title={session.title}
                      aria-current={active ? "true" : undefined}
                    >
                      <span className="session-item-top">
                        <span className="session-item-title">{session.title}</span>
                        {runningSessionIds.has(session.id) && (
                          <span className="running-dot" aria-label="运行中" />
                        )}
                      </span>
                      <span className="session-item-preview">
                        {session.preview || "开始新的对话"}
                      </span>
                    </button>
                    <div className="session-actions">
                      <button
                        type="button"
                        className="session-action"
                        aria-label="重命名会话"
                        title="重命名会话"
                        onClick={(event) => {
                          event.stopPropagation();
                          startRename(session);
                        }}
                      >
                        <Pencil size={13} />
                      </button>
                      <button
                        type="button"
                        className="session-action"
                        aria-label="删除会话"
                        title="删除会话"
                        onClick={(event) => {
                          event.stopPropagation();
                          onRequestDeleteSession(session);
                        }}
                      >
                        <Trash2 size={13} />
                      </button>
                    </div>
                  </>
                )}
              </div>
            );
          })}
        </div>
      </div>

      <div className="sidebar-bottom">
        <nav className="sidebar-nav" aria-label="功能">
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            const active = view === item.view;
            return (
              <button
                key={item.view}
                type="button"
                className={clsx("nav-item", active && "is-active")}
                aria-current={active ? "page" : undefined}
                title={collapsed ? item.label : undefined}
                onClick={() => onNavigate(item.view)}
              >
                <Icon size={18} strokeWidth={1.9} />
                <span className="sidebar-label">{item.label}</span>
              </button>
            );
          })}
        </nav>
        <div className="sidebar-status" title={mode === "demo" ? "演示模式" : connected ? "已连接" : "连接中断"}>
          <span
            className={clsx(
              "status-dot",
              mode === "demo" && "status-dot-demo",
              !connected && "status-dot-offline",
            )}
          />
          <span className="sidebar-label">
            {mode === "demo" ? "演示模式" : connected ? "已连接" : "连接中断"}
          </span>
        </div>
      </div>
    </aside>
  );
}

export function SidebarChatIcon() {
  return <MessageSquareText size={18} strokeWidth={1.9} />;
}
