import {
  CheckCircle2,
  ChevronRight,
  Download,
  History,
  LoaderCircle,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Trash2,
  Wrench,
  XCircle,
} from "lucide-react";
import { useMemo, useState } from "react";
import { toast } from "sonner";
import type { Bridge } from "../lib/bridge";
import type { AuditRow, RunRecord, RunToolTrace, SessionSummary } from "../lib/types";
import {
  formatDate,
  formatDateGroup,
  formatDuration,
  formatTime,
  permissionLabel,
  shortHash,
} from "../lib/format";
import { Sheet } from "../components/Sheet";
import { ConfirmSheet } from "../components/ConfirmSheet";
import { Button, EmptyState, StatusPill } from "../components/ui";

interface RunsPageProps {
  bridge: Bridge;
  runs: RunRecord[];
  sessions: SessionSummary[];
  onRefresh: () => Promise<void> | void;
}

function runTone(status: string): "success" | "danger" | "warning" | "neutral" {
  if (status === "completed") return "success";
  if (status === "failed") return "danger";
  if (status === "running") return "warning";
  return "neutral";
}

function runLabel(status: string): string {
  if (status === "completed") return "已完成";
  if (status === "failed") return "失败";
  if (status === "running") return "运行中";
  if (status === "cancelled") return "已取消";
  return status;
}

function decisionLabel(decision: string): string {
  switch (decision) {
    case "allowed:install_consent":
      return "按安装同意放行";
    case "allowed:once":
      return "允许一次";
    case "allowed:session":
      return "本会话允许";
    case "allowed:session_grant":
      return "沿用会话授权";
    case "allowed:workspace_grant":
      return "沿用工作区授权";
    case "allowed:workspace_always":
      return "此工作区始终允许";
    case "allowed:full_access":
      return "完全权限放行";
    case "denied":
      return "已拒绝";
    case "denied:mode":
      return "权限模式阻止";
    default:
      return decision.startsWith("denied") ? "已拒绝" : decision;
  }
}

function decisionTone(decision: string): "success" | "danger" | "neutral" {
  if (decision.startsWith("allowed")) return "success";
  if (decision.startsWith("denied")) return "danger";
  return "neutral";
}

function AuditRowView({ audit }: { audit: AuditRow }) {
  const allowed = audit.decision.startsWith("allowed");
  return (
    <div className="audit-row">
      <div className={`audit-icon ${allowed ? "allowed" : "denied"}`}>
        {allowed ? <ShieldCheck size={17} /> : <ShieldAlert size={17} />}
      </div>
      <div className="audit-main">
        <div className="audit-head">
          <strong>{permissionLabel(audit.permission)}</strong>
          <code>{audit.permission}</code>
          {audit.extension_id && (
            <span className="audit-extension">
              {audit.extension_id}@{audit.extension_version}
            </span>
          )}
        </div>
        <p className="audit-summary">{audit.summary || "—"}</p>
        <div className="audit-meta">
          <span>作用域 {audit.scope}</span>
          <span>{formatTime(audit.ts)}</span>
        </div>
      </div>
      <StatusPill tone={decisionTone(audit.decision)}>{decisionLabel(audit.decision)}</StatusPill>
    </div>
  );
}

function ToolTraceRow({ tool }: { tool: RunToolTrace }) {
  const ok = tool.status === "ok";
  return (
    <div className="audit-row tool-trace-row">
      <div className={`audit-icon ${ok ? "allowed" : "denied"}`}>
        <Wrench size={16} />
      </div>
      <div className="audit-main">
        <div className="audit-head">
          <strong>{tool.name}</strong>
          <code>{tool.model_tool_call_id}</code>
          {tool.truncated && <span className="audit-extension">原文已溢写</span>}
        </div>
        {tool.args_summary && <p className="audit-summary">{tool.args_summary}</p>}
        <div className="audit-meta">
          <span>{formatDuration(tool.duration_ms ?? undefined) || "耗时未知"}</span>
          <span>
            {tool.exit_code != null ? `退出码 ${tool.exit_code}` : tool.error_code || "无退出码"}
          </span>
          <span>{tool.output_bytes ?? 0} 字节原始结果</span>
          {tool.truncated && tool.returned_chars != null && (
            <span>模型收到 {tool.returned_chars} 字符</span>
          )}
        </div>
      </div>
      <StatusPill tone={ok ? "success" : "danger"}>{ok ? "成功" : "失败"}</StatusPill>
    </div>
  );
}

function RunDetailSheet({
  bridge,
  run,
  sessions,
  open,
  onOpenChange,
  loading,
}: {
  bridge: Bridge;
  run: RunRecord | null;
  sessions: SessionSummary[];
  open: boolean;
  onOpenChange: (open: boolean) => void;
  loading: boolean;
}) {
  const sessionTitle = (sessionId: string) =>
    sessions.find((session) => session.id === sessionId)?.title ?? "已删除或未知的会话";

  return (
    <Sheet
      open={open}
      onOpenChange={onOpenChange}
      title="运行详情"
      description={run ? `运行 ${shortHash(run.id, 12)}…` : "正在读取运行记录"}
      icon={<History size={22} />}
      size="large"
    >
      {loading || !run ? (
        <div className="sheet-loading">
          <LoaderCircle className="spin" size={20} />
          正在读取运行记录…
        </div>
      ) : (
        <>
          <div className="detail-topline">
            <StatusPill tone={runTone(run.status)}>{runLabel(run.status)}</StatusPill>
            <span className="meta-chip">{run.tool_calls} 次工具调用</span>
          </div>
          <div className="kv-card run-kv">
            <div className="kv-row">
              <span className="kv-label">会话</span>
              <span className="kv-value">{sessionTitle(run.session_id)}</span>
            </div>
            <div className="kv-row">
              <span className="kv-label">开始时间</span>
              <span className="kv-value">{formatDate(run.started_at)}</span>
            </div>
            <div className="kv-row">
              <span className="kv-label">结束时间</span>
              <span className="kv-value">{run.finished_at ? formatDate(run.finished_at) : "尚未结束"}</span>
            </div>
            <div className="kv-row">
              <span className="kv-label">运行 ID</span>
              <span className="kv-value">
                <code>{run.id}</code>
              </span>
            </div>
          </div>
          {run.error && (
            <div className="callout callout-danger" role="alert">
              <XCircle size={17} />
              <div>
                <strong>错误信息</strong>
                <p>{run.error}</p>
              </div>
            </div>
          )}
          <section className="sheet-section">
            <div className="sheet-section-heading">
              <h3>工具调用</h3>
              <span>{run.tools?.length ?? 0} 条</span>
            </div>
            {!run.tools || run.tools.length === 0 ? (
              <div className="permission-empty">
                <Wrench size={17} />
                这次运行没有记录到工具调用。
              </div>
            ) : (
              <div className="audit-list">
                {run.tools.map((tool, index) => (
                  <ToolTraceRow key={`${tool.model_tool_call_id}-${index}`} tool={tool} />
                ))}
              </div>
            )}
            <p className="detail-hint">
              仅记录调用身份、耗时、状态、错误码和结果大小；完整 spill 原文与图片字节不会写入诊断包。
            </p>
          </section>
          <section className="sheet-section">
            <div className="sheet-section-heading">
              <h3>权限与能力决定</h3>
              <span>{run.audit?.length ?? 0} 条</span>
            </div>
            {!run.audit || run.audit.length === 0 ? (
              <div className="permission-empty">
                <ShieldCheck size={17} />
                这次运行没有留下权限决定。
              </div>
            ) : (
              <div className="audit-list">
                {run.audit.map((audit, index) => (
                  <AuditRowView key={`${audit.ts}-${index}`} audit={audit} />
                ))}
              </div>
            )}
            <p className="detail-hint">
              审计记录展示能力代理做出的决定，不包含模型输入、插件参数或 API 密钥。
            </p>
          </section>
        </>
      )}
    </Sheet>
  );
}

export function RunsPage({ bridge, runs, sessions, onRefresh }: RunsPageProps) {
  const [detailOpen, setDetailOpen] = useState(false);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detail, setDetail] = useState<RunRecord | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [runToDelete, setRunToDelete] = useState<RunRecord | null>(null);
  const [clearConfirm, setClearConfirm] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [exporting, setExporting] = useState(false);

  const groups = useMemo(() => {
    const map = new Map<string, RunRecord[]>();
    const sorted = [...runs].sort(
      (a, b) => new Date(b.started_at).getTime() - new Date(a.started_at).getTime(),
    );
    for (const run of sorted) {
      const label = formatDateGroup(run.started_at);
      const list = map.get(label) ?? [];
      list.push(run);
      map.set(label, list);
    }
    return [...map.entries()];
  }, [runs]);

  const openRun = async (run: RunRecord) => {
    setDetail(run);
    setDetailOpen(true);
    setDetailLoading(true);
    try {
      const full = await bridge.request<RunRecord>("runs.get", { run_id: run.id });
      setDetail(full);
    } catch (error) {
      toast.error("无法读取运行详情", {
        description: error instanceof Error ? error.message : String(error),
      });
    } finally {
      setDetailLoading(false);
    }
  };

  const refresh = async () => {
    setRefreshing(true);
    try {
      await onRefresh();
    } finally {
      setRefreshing(false);
    }
  };

  const deleteRun = async () => {
    if (!runToDelete) return;
    setDeleting(true);
    try {
      await bridge.request("runs.delete", { run_id: runToDelete.id });
      if (detail?.id === runToDelete.id) {
        setDetailOpen(false);
      }
      setRunToDelete(null);
      await onRefresh();
      toast.success("运行记录已删除");
    } catch (error) {
      toast.error("删除运行记录失败", {
        description: error instanceof Error ? error.message : String(error),
      });
    } finally {
      setDeleting(false);
    }
  };

  const clearLogs = async () => {
    setDeleting(true);
    try {
      await bridge.request("runs.clear");
      setClearConfirm(false);
      setDetailOpen(false);
      await onRefresh();
      toast.success("运行记录已清空");
    } catch (error) {
      toast.error("清空运行记录失败", {
        description: error instanceof Error ? error.message : String(error),
      });
    } finally {
      setDeleting(false);
    }
  };

  const exportDiagnostics = async () => {
    setExporting(true);
    try {
      const result = await bridge.request<{ path: string; file_count: number; bytes: number }>(
        "diagnostics.export",
      );
      toast.success("诊断包已导出", {
        description: `${result.file_count} 个文件 · ${result.path}`,
      });
    } catch (error) {
      toast.error("导出诊断包失败", {
        description: error instanceof Error ? error.message : String(error),
      });
    } finally {
      setExporting(false);
    }
  };

  const sessionTitle = (sessionId: string) =>
    sessions.find((session) => session.id === sessionId)?.title ?? "未知会话";

  return (
    <section className="page" aria-label="运行记录">
      <div className="page-inner page-inner-wide">
        <header className="page-header">
          <div>
            <h1>运行记录</h1>
            <p>工具调用、权限决定与错误都会留下可回看的记录。</p>
          </div>
          <div className="page-header-actions">
            <Button
              variant="ghost"
              pill
              icon={<Download size={15} />}
              loading={exporting}
              onClick={() => void exportDiagnostics()}
            >
              导出诊断包
            </Button>
            <Button
              variant="ghost"
              pill
              icon={<Trash2 size={15} />}
              disabled={runs.length === 0}
              onClick={() => setClearConfirm(true)}
            >
              清空日志
            </Button>
            <Button
              variant="secondary"
              pill
              icon={<RefreshCw size={15} />}
              loading={refreshing}
              onClick={() => void refresh()}
            >
              刷新
            </Button>
          </div>
        </header>

        {groups.length === 0 ? (
          <div className="list-card">
            <EmptyState
              icon={<History size={24} />}
              title="还没有运行记录"
              description="在对话里发出第一个任务后，这里会显示每次运行的状态和权限决定。"
            />
          </div>
        ) : (
          <div className="runs-groups">
            {groups.map(([label, items]) => (
              <div key={label} className="runs-group">
                <div className="runs-date">{label}</div>
                <div className="list-card">
                  {items.map((run) => (
                    <div key={run.id} className="run-row-wrap">
                      <button
                        type="button"
                        className="run-row"
                        onClick={() => void openRun(run)}
                      >
                        <span className={`run-status-icon run-${runTone(run.status)}`}>
                          {run.status === "completed" ? (
                            <CheckCircle2 size={18} />
                          ) : run.status === "failed" ? (
                            <XCircle size={18} />
                          ) : (
                            <LoaderCircle
                              size={18}
                              className={run.status === "running" ? "spin" : undefined}
                            />
                          )}
                        </span>
                        <span className="run-main">
                          <span className="run-title-line">
                            <span className="run-title">{sessionTitle(run.session_id)}</span>
                            <span className="run-status-text">{runLabel(run.status)}</span>
                          </span>
                          <span className="run-meta">
                            {formatTime(run.started_at)} · {run.tool_calls} 次工具调用 ·{" "}
                            {shortHash(run.id, 8)}
                          </span>
                          {run.error && <span className="run-error">{run.error}</span>}
                        </span>
                        <ChevronRight size={18} className="run-chevron" aria-hidden="true" />
                      </button>
                      <button
                        type="button"
                        className="run-delete"
                        aria-label="删除这条运行记录"
                        title="删除这条运行记录"
                        onClick={() => setRunToDelete(run)}
                      >
                        <Trash2 size={15} />
                      </button>
                    </div>
                  ))}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      <RunDetailSheet
        bridge={bridge}
        run={detail}
        sessions={sessions}
        open={detailOpen}
        onOpenChange={setDetailOpen}
        loading={detailLoading}
      />
      <ConfirmSheet
        open={runToDelete != null}
        onOpenChange={(open) => {
          if (!open) setRunToDelete(null);
        }}
        title="删除这条运行记录？"
        description="将同时删除这次运行的权限审计记录，且无法恢复。"
        confirmLabel="删除"
        busy={deleting}
        onConfirm={() => void deleteRun()}
      />
      <ConfirmSheet
        open={clearConfirm}
        onOpenChange={setClearConfirm}
        title="清空全部运行记录？"
        description="将删除所有运行记录及其权限审计记录；会话和消息不会被删除。"
        confirmLabel="清空"
        busy={deleting}
        onConfirm={() => void clearLogs()}
      />
    </section>
  );
}
