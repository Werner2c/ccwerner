import {
  BookOpen,
  Package,
  Play,
  Puzzle,
  ShieldAlert,
  ShieldCheck,
  Square,
  type LucideIcon,
} from "lucide-react";
import { clsx } from "clsx";
import type { ExtensionSummary, PermissionView } from "../lib/types";
import { RISK_LABELS, extensionTypeLabel, permissionLabel } from "../lib/format";
import { StatusPill } from "./ui";

const TYPE_ICONS: Record<string, LucideIcon> = {
  skill: BookOpen,
  plugin: Puzzle,
};

export function ExtensionIcon({ type, size = "md" }: { type: string; size?: "md" | "lg" }) {
  const Icon = TYPE_ICONS[type] ?? Package;
  return (
    <span
      className={clsx("extension-icon", size === "lg" && "extension-icon-lg")}
      aria-hidden="true"
    >
      <Icon size={size === "lg" ? 24 : 19} strokeWidth={1.8} />
    </span>
  );
}

export function ExtensionStatusPill({ extension }: { extension: ExtensionSummary }) {
  if (extension.status === "verified") {
    return <StatusPill tone="success">已验证</StatusPill>;
  }
  if (extension.status === "failed") {
    return <StatusPill tone="danger">测试失败</StatusPill>;
  }
  return <StatusPill tone="warning">未验证</StatusPill>;
}

export function ExtensionEnabledPill({ enabled }: { enabled: boolean }) {
  return (
    <span className={clsx("enabled-pill", enabled && "is-enabled")}>
      {enabled ? <Play size={11} fill="currentColor" strokeWidth={0} /> : <Square size={10} fill="currentColor" strokeWidth={0} />}
      <span>{enabled ? "已启用" : "已禁用"}</span>
    </span>
  );
}

export function PermissionChips({
  permissions,
  max = 3,
}: {
  permissions: PermissionView[];
  max?: number;
}) {
  if (permissions.length === 0) {
    return <span className="permission-none">无需额外权限</span>;
  }
  const visible = permissions.slice(0, max);
  return (
    <span className="permission-chips">
      {visible.map((permission) => (
        <span
          className={clsx("permission-chip", permission.risk === "high" && "permission-chip-high")}
          key={`${permission.id}:${permission.scope}`}
          title={`${permission.id} · ${permission.scope} · ${RISK_LABELS[permission.risk]}`}
        >
          {permission.risk === "high" && <ShieldAlert size={11} />}
          {permissionLabel(permission.id)}
        </span>
      ))}
      {permissions.length > max && (
        <span className="permission-chip permission-chip-more">+{permissions.length - max}</span>
      )}
    </span>
  );
}

export function PermissionRow({ permission }: { permission: PermissionView }) {
  return (
    <div className="permission-row">
      <div className={clsx("permission-icon", `risk-${permission.risk}`)}>
        {permission.risk === "high" ? <ShieldAlert size={18} /> : <ShieldCheck size={18} />}
      </div>
      <div className="permission-main">
        <div className="permission-title-line">
          <strong>{permissionLabel(permission.id)}</strong>
          <span className="permission-code">{permission.id}</span>
          <span className={clsx("risk-label", `risk-${permission.risk}`)}>
            {RISK_LABELS[permission.risk]}
          </span>
        </div>
        <div className="permission-scope">
          作用域：<code>{permission.scope}</code>
        </div>
        <p className="permission-reason">{permission.reason}</p>
      </div>
    </div>
  );
}

export function ExtensionTrustWarning() {
  return (
    <div className="trust-warning">
      <ShieldAlert size={18} />
      <div>
        <strong>包含需要信任的 Python 工具代码</strong>
        <p>
          子进程隔离不是操作系统级沙箱。能力代理会约束经过 <code>PluginContext</code>{" "}
          的调用，但不能阻止插件代码直接访问操作系统。
        </p>
      </div>
    </div>
  );
}

export function typeLabel(type: string): string {
  return extensionTypeLabel(type);
}
