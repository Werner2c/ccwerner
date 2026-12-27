import { LockKeyhole, ShieldAlert } from "lucide-react";
import { useEffect, useState } from "react";
import type { ApprovalChoice, ApprovalRequestPayload } from "../lib/types";
import { RISK_LABELS, permissionLabel, scopeLabel } from "../lib/format";
import { Sheet } from "./Sheet";
import { Button } from "./ui";

interface ApprovalSheetProps {
  request: ApprovalRequestPayload | null;
  requestKey: string;
  onDecision: (decision: ApprovalChoice) => Promise<void> | void;
}

export function ApprovalSheet({ request, requestKey, onDecision }: ApprovalSheetProps) {
  const [submitting, setSubmitting] = useState<ApprovalChoice | null>(null);

  useEffect(() => {
    setSubmitting(null);
  }, [requestKey]);

  if (!request) return null;

  const isPlugin = request.kind === "plugin";
  const highRisk = request.risk === "high";
  const busy = submitting != null;

  const choose = async (choice: ApprovalChoice) => {
    if (busy) return;
    setSubmitting(choice);
    try {
      await onDecision(choice);
    } finally {
      setSubmitting(null);
    }
  };

  const showSession = isPlugin && !highRisk;
  const showWorkspace = isPlugin;

  return (
    <Sheet
      open
      onOpenChange={() => undefined}
      dismissible={false}
      title={`允许「${permissionLabel(request.permission)}」吗？`}
      description="能力代理在调用前停下，等待你的决定。"
      icon={<ShieldAlert size={23} />}
      size="small"
      footer={
        <div className="sheet-actions-stack">
          <Button
            variant="primary"
            pill
            loading={submitting === "allow_once"}
            disabled={busy}
            onClick={() => void choose("allow_once")}
          >
            仅本次允许
          </Button>
          {showSession && (
            <Button
              variant="secondary"
              pill
              loading={submitting === "allow_session"}
              disabled={busy}
              onClick={() => void choose("allow_session")}
            >
              本会话内允许
            </Button>
          )}
          {showWorkspace && (
            <Button
              variant="secondary"
              pill
              loading={submitting === "allow_workspace"}
              disabled={busy}
              onClick={() => void choose("allow_workspace")}
            >
              {highRisk ? "此工作区始终允许（之后不再询问）" : "此工作区始终允许"}
            </Button>
          )}
          <Button
            variant="ghost"
            pill
            className="btn-deny"
            loading={submitting === "deny"}
            disabled={busy}
            onClick={() => void choose("deny")}
          >
            拒绝
          </Button>
        </div>
      }
    >
      <div className="approval-context">
        {isPlugin ? (
          <span className="context-chip">
            <LockKeyhole size={13} />
             插件 {request.extension_id}@{request.extension_version}
          </span>
        ) : (
          <span className="context-chip">
            <LockKeyhole size={13} />
            内置工具
          </span>
        )}
        <span className={`risk-pill risk-${request.risk}`}>{RISK_LABELS[request.risk]}</span>
      </div>

      <div className="approval-action">
        <span className="approval-label">将要执行</span>
        <p>{request.summary}</p>
      </div>

      <div className="approval-reason">
        <span className="approval-label">为什么需要</span>
        <p>{request.reason}</p>
      </div>

      <div className="approval-details">
        <div>
          <span>权限</span>
          <code>{request.permission}</code>
        </div>
        <div>
          <span>作用域</span>
          <strong>{scopeLabel(request.permission, request.scope)}</strong>
        </div>
      </div>

      {highRisk && (
        <div className="callout callout-warning">
          <ShieldAlert size={17} />
          <div>
            <strong>这是高风险操作</strong>
            <p>
              {isPlugin
                ? "本次只会单独授权一次；只有明确选择「此工作区始终允许」后，同一版本和权限范围才不再询问。"
                : "内置命令工具不提供长期授权，每次运行都需要再次确认。"}
            </p>
          </div>
        </div>
      )}
    </Sheet>
  );
}
