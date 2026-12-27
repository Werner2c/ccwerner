import type { ApprovalChoice, ExtensionDetail, ExtensionSummary, PermissionView, Risk } from "./types";

export const PERMISSION_LABELS: Record<string, string> = {
  "fs.read": "读取文件",
  "fs.write": "写入文件",
  "net.http": "访问网络",
  "shell.exec": "执行命令",
  "gpu.comfyui": "ComfyUI 生图与显存切换",
  "python.execute": "运行 Python",
};

export const RISK_LABELS: Record<Risk, string> = {
  low: "低风险",
  medium: "中风险",
  high: "高风险",
};

export function permissionLabel(id: string): string {
  return PERMISSION_LABELS[id] ?? id;
}

export function scopeLabel(permission: string, scope: string): string {
  if (
    permission === "fs.read" ||
    permission === "fs.write" ||
    permission === "shell.exec" ||
    permission === "gpu.comfyui"
  ) {
    return "当前工作区";
  }
  return scope;
}

export function extensionTypeLabel(type: string): string {
  switch (type) {
    case "skill":
      return "技能";
    case "plugin":
      return "插件";
    default:
      return type;
  }
}

export function formatDate(value?: string | null): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat("zh-CN", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(date);
}

export function formatTime(value?: string | null): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat("zh-CN", {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  }).format(date);
}

export function formatShortDate(value?: string | null): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat("zh-CN", { month: "2-digit", day: "2-digit" }).format(date);
}

export function formatDateGroup(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "较早";
  const today = new Date();
  const startOf = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const diffDays = Math.round((startOf(today) - startOf(date)) / 86_400_000);
  if (diffDays === 0) return "今天";
  if (diffDays === 1) return "昨天";
  if (diffDays < 7) return `${diffDays} 天前`;
  return new Intl.DateTimeFormat("zh-CN", { year: "numeric", month: "long", day: "numeric" }).format(
    date,
  );
}

export function formatDuration(ms?: number): string {
  if (ms == null) return "";
  if (ms < 1000) return `${ms} ms`;
  return `${(ms / 1000).toFixed(ms < 10_000 ? 1 : 0)} s`;
}

export function shortHash(value: string, length = 10): string {
  return value ? value.slice(0, length) : "—";
}

export function prettyJson(value: unknown): string {
  if (value == null) return "";
  if (typeof value === "string") {
    try {
      const parsed = JSON.parse(value);
      return JSON.stringify(parsed, null, 2);
    } catch {
      return value;
    }
  }
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

export function permissionsToGrant(permissions: PermissionView[]): { id: string; scope: string }[] {
  return permissions.map((p) => ({ id: p.id, scope: p.scope }));
}

export function groupExtensions(extensions: ExtensionSummary[]): { id: string; name: string; versions: ExtensionSummary[] }[] {
  const map = new Map<string, ExtensionSummary[]>();
  for (const extension of extensions) {
    const list = map.get(extension.id) ?? [];
    list.push(extension);
    map.set(extension.id, list);
  }
  return [...map.entries()]
    .map(([id, versions]) => ({
      id,
      name: versions[0]?.name ?? id,
      versions: [...versions].sort((a, b) => {
        if (a.enabled !== b.enabled) return a.enabled ? -1 : 1;
        return new Date(b.installed_at).getTime() - new Date(a.installed_at).getTime();
      }),
    }))
    .sort((a, b) => a.name.localeCompare(b.name, "zh-CN"));
}

export function approvalDecisionLabel(decision: ApprovalChoice): string {
  switch (decision) {
    case "allow_once":
      return "允许一次";
    case "allow_session":
      return "本会话允许";
    case "allow_workspace":
      return "此工作区始终允许";
    default:
      return "拒绝";
  }
}

export function isExtensionDetail(value: unknown): value is ExtensionDetail {
  return Boolean(value && typeof value === "object" && "manifest" in value);
}
