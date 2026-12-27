import {
  ChevronDown,
  FlaskConical,
  PackageOpen,
  Plus,
  Puzzle,
  Search,
  X,
} from "lucide-react";
import { useMemo, useRef, useState } from "react";
import { clsx } from "clsx";
import { toast } from "sonner";
import type { Bridge } from "../lib/bridge";
import type { ExtensionDetail, ExtensionSummary, Inspection } from "../lib/types";
import { extensionTypeLabel, groupExtensions } from "../lib/format";
import { Button, EmptyState, IconButton, Spinner } from "../components/ui";
import {
  ExtensionIcon,
  ExtensionStatusPill,
  PermissionChips,
} from "../components/ExtensionBits";
import { ExtensionDetailSheet } from "../components/ExtensionDetailSheet";
import { PluginInstallSheet } from "../components/PluginInstallSheet";

type StatusFilter = "all" | "enabled" | "disabled";

interface PluginsPageProps {
  bridge: Bridge;
  extensions: ExtensionSummary[];
  onChanged: () => Promise<void> | void;
}

function extensionKey(extension: ExtensionSummary): string {
  return `${extension.id}@${extension.version}`;
}

function PluginCard({
  extension,
  versionsCount,
  detailLoading,
  toggling,
  testing,
  onOpen,
  onToggle,
  onRetest,
}: {
  extension: ExtensionSummary;
  versionsCount: number;
  detailLoading: boolean;
  toggling: boolean;
  testing: boolean;
  onOpen: (extension: ExtensionSummary) => void;
  onToggle: (extension: ExtensionSummary) => void;
  onRetest: (extension: ExtensionSummary) => void;
}) {
  const switchDisabled = toggling || testing;
  return (
    <article
      className={clsx("extension-card", extension.enabled && "is-enabled")}
      onClick={() => onOpen(extension)}
    >
      <div className="extension-card-top">
        <ExtensionIcon type={extension.type} size="lg" />
        <div className="extension-card-heading">
          <div className="extension-card-title-line">
            <h3 className="extension-name">{extension.name}</h3>
            <span className={clsx("extension-type-chip", "extension-type-plugin")}>
              {extensionTypeLabel(extension.type)}
            </span>
          </div>
          <div className="extension-card-meta-line">
            <span className="extension-card-id">{extension.id}</span>
            <ExtensionStatusPill extension={extension} />
            {versionsCount > 1 && (
              <span className="version-count">{versionsCount} 个版本</span>
            )}
          </div>
        </div>
        <button
          type="button"
          role="switch"
          aria-checked={extension.enabled}
          aria-label={`${extension.enabled ? "禁用" : "启用"} ${extension.name}`}
          aria-busy={toggling}
          title={
            !extension.enabled && extension.status !== "verified"
              ? "未验证或测试失败的插件需要先在详情中确认"
              : extension.enabled
                ? "禁用插件"
                : "启用插件"
          }
          className={clsx("extension-switch", extension.enabled && "is-on")}
          disabled={switchDisabled}
          onClick={(event) => {
            event.stopPropagation();
            onToggle(extension);
          }}
        >
          {toggling ? (
            <Spinner size={12} />
          ) : (
            <span className="extension-switch-thumb" aria-hidden="true" />
          )}
        </button>
      </div>

      <p className="extension-card-desc">{extension.description || "没有提供描述。"}</p>

      {extension.permissions.length > 0 && (
        <div className="extension-card-permissions">
          <PermissionChips permissions={extension.permissions} max={2} />
        </div>
      )}

      <div className="extension-card-footer">
        <div className="extension-card-meta">
          <span className="extension-version">v{extension.version}</span>
          {extension.needs_trust && <span className="meta-chip">需信任代码</span>}
          <span className="extension-card-tool-count">
            {extension.tools.length > 0 ? `${extension.tools.length} 个工具` : "无工具"}
            {extension.has_skill ? " · 含技能" : ""}
          </span>
        </div>
        <div className="extension-card-actions">
          <IconButton
            label={`重新测试 ${extension.name}`}
            disabled={testing || toggling}
            onClick={(event) => {
              event.stopPropagation();
              onRetest(extension);
            }}
          >
            {testing ? <Spinner size={14} /> : <FlaskConical size={16} />}
          </IconButton>
          <Button
            variant="secondary"
            size="sm"
            loading={detailLoading}
            onClick={(event) => {
              event.stopPropagation();
              onOpen(extension);
            }}
          >
            详情
          </Button>
        </div>
      </div>
    </article>
  );
}

export function PluginsPage({ bridge, extensions, onChanged }: PluginsPageProps) {
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  const [search, setSearch] = useState("");
  const [detail, setDetail] = useState<ExtensionDetail | null>(null);
  const [detailOpen, setDetailOpen] = useState(false);
  const [detailLoading, setDetailLoading] = useState<string | null>(null);
  const [inspection, setInspection] = useState<Inspection | null>(null);
  const [installOpen, setInstallOpen] = useState(false);
  const [zipPath, setZipPath] = useState("");
  const [inspecting, setInspecting] = useState(false);
  const [togglingKey, setTogglingKey] = useState<string | null>(null);
  const [testingKey, setTestingKey] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  const pluginGroups = useMemo(
    () => groupExtensions(extensions.filter((extension) => extension.type === "plugin")),
    [extensions],
  );

  const query = search.trim().toLowerCase();

  const visibleGroups = useMemo(() => {
    return pluginGroups.filter((group) => {
      const extension = group.versions[0];
      if (!extension) return false;
      if (statusFilter === "enabled" && !extension.enabled) return false;
      if (statusFilter === "disabled" && extension.enabled) return false;
      if (!query) return true;
      return [group.name, extension.id, extension.description].some((value) =>
        value.toLowerCase().includes(query),
      );
    });
  }, [pluginGroups, statusFilter, query]);

  const selectedVersions = useMemo(() => {
    if (!detail) return [];
    return pluginGroups.find((group) => group.id === detail.id)?.versions ?? [];
  }, [detail, pluginGroups]);

  const hasActiveFilters = Boolean(search.trim()) || statusFilter !== "all";

  const clearFilters = () => {
    setSearch("");
    setStatusFilter("all");
  };

  const openDetail = async (extension: ExtensionSummary) => {
    const key = extensionKey(extension);
    setDetailLoading(key);
    try {
      const next = await bridge.request<ExtensionDetail>("extensions.get", {
        extension_id: extension.id,
        version: extension.version,
      });
      setDetail(next);
      setDetailOpen(true);
    } catch (error) {
      toast.error("无法读取插件详情", {
        description: error instanceof Error ? error.message : String(error),
      });
    } finally {
      setDetailLoading(null);
    }
  };

  const togglePlugin = async (extension: ExtensionSummary) => {
    const key = extensionKey(extension);
    if (togglingKey || testingKey) return;
    if (!extension.enabled && extension.status !== "verified") {
      await openDetail(extension);
      return;
    }
    setTogglingKey(key);
    try {
      if (extension.enabled) {
        await bridge.request<ExtensionDetail>("extensions.disable", {
          extension_id: extension.id,
          version: extension.version,
        });
        toast.success(`${extension.name} 已禁用`);
      } else {
        await bridge.request<ExtensionDetail>("extensions.enable", {
          extension_id: extension.id,
          version: extension.version,
          allow_unverified: false,
        });
        toast.success(`${extension.name} 已启用`);
      }
      await onChanged();
    } catch (error) {
      toast.error("操作没有完成", {
        description: error instanceof Error ? error.message : String(error),
      });
    } finally {
      setTogglingKey(null);
    }
  };

  const retestPlugin = async (extension: ExtensionSummary) => {
    const key = extensionKey(extension);
    if (testingKey || togglingKey) return;
    setTestingKey(key);
    try {
      const updated = await bridge.request<ExtensionDetail>("extensions.test", {
        extension_id: extension.id,
        version: extension.version,
      });
      if (updated.status === "failed") {
        toast.error(`${extension.name} 测试仍未通过`, {
          description: "插件保持禁用，请查看详情中的失败用例。",
        });
      } else {
        toast.success(`${extension.name} 测试已完成`, {
          description: `${updated.tests?.passed ?? 0} 项通过，${updated.tests?.failed ?? 0} 项失败。`,
        });
      }
      await onChanged();
    } catch (error) {
      toast.error("测试没有完成", {
        description: error instanceof Error ? error.message : String(error),
      });
    } finally {
      setTestingKey(null);
    }
  };

  const inspectPath = async (path: string) => {
    setInspecting(true);
    try {
      const next = await bridge.request<Inspection>("extensions.inspect", { path });
      if (next.manifest.type !== "plugin") {
        toast.error("这不是插件包", {
          description: "技能请在技能页上传 AstrBot 风格的原始 zip。",
        });
        return;
      }
      setInspection(next);
      setZipPath(path);
      setInstallOpen(true);
    } catch (error) {
      toast.error("这个插件没有通过检查", {
        description: error instanceof Error ? error.message : String(error),
      });
    } finally {
      setInspecting(false);
    }
  };

  const chooseZip = async () => {
    if (bridge.mode === "desktop") {
      try {
        const { open } = await import("@tauri-apps/plugin-dialog");
        const selected = await open({
          title: "选择插件压缩包",
          multiple: false,
          directory: false,
          filters: [{ name: "CCWerner 插件压缩包", extensions: ["zip"] }],
        });
        if (typeof selected === "string") await inspectPath(selected);
      } catch (error) {
        toast.error("无法打开文件选择器", {
          description: error instanceof Error ? error.message : String(error),
        });
      }
      return;
    }
    fileInputRef.current?.click();
  };

  return (
    <section className="page" aria-label="插件">
      <div className="page-inner page-inner-extensions">
        <header className="page-header extension-page-header">
          <div>
            <h1>插件</h1>
            <p>管理工具插件。Python 代码在独立 worker 中运行，调用经过能力代理约束。</p>
          </div>
          <Button
            variant="primary"
            pill
            icon={<Plus size={17} strokeWidth={2.2} />}
            loading={inspecting}
            onClick={() => void chooseZip()}
          >
            {inspecting ? "正在检查…" : "安装插件"}
          </Button>
        </header>

        <div className="extension-toolbar">
          <div className="extension-toolbar-title">
            已安装 <span className="extension-type-count">{pluginGroups.length}</span>
          </div>
          <div className="extension-toolbar-controls">
            <label className="extension-search">
              <Search size={15} aria-hidden="true" />
              <input
                type="search"
                value={search}
                onChange={(event) => setSearch(event.target.value)}
                placeholder="搜索插件…"
                aria-label="搜索插件"
              />
              {search && (
                <button
                  type="button"
                  className="extension-search-clear"
                  aria-label="清除搜索"
                  title="清除搜索"
                  onClick={() => setSearch("")}
                >
                  <X size={13} />
                </button>
              )}
            </label>
            <div className="extension-status-filter">
              <select
                value={statusFilter}
                onChange={(event) => setStatusFilter(event.target.value as StatusFilter)}
                aria-label="按启用状态筛选"
              >
                <option value="all">全部状态</option>
                <option value="enabled">已启用</option>
                <option value="disabled">已禁用</option>
              </select>
              <ChevronDown size={14} aria-hidden="true" />
            </div>
          </div>
        </div>

        <div className="extension-list-meta">
          <span>{visibleGroups.length} 个插件</span>
          <span className="extension-list-note">本地验证通过 ≠ 安全审计通过</span>
        </div>

        {pluginGroups.length === 0 ? (
          <div className="list-card">
            <EmptyState
              icon={<Puzzle size={28} />}
              title="还没有插件"
              description="安装插件压缩包，CCWerner 会先校验清单与权限，再在独立 worker 中测试它。"
              action={
                <Button
                  variant="primary"
                  pill
                  icon={<Plus size={16} />}
                  loading={inspecting}
                  onClick={() => void chooseZip()}
                >
                  安装插件
                </Button>
              }
            />
          </div>
        ) : visibleGroups.length === 0 ? (
          <div className="list-card">
            <EmptyState
              icon={<PackageOpen size={24} />}
              title="没有匹配的插件"
              description="尝试更换关键词或清除筛选条件。"
              action={
                <Button variant="secondary" pill onClick={clearFilters}>
                  清除筛选
                </Button>
              }
            />
          </div>
        ) : (
          <div className="extension-grid" aria-label="已安装插件">
            {visibleGroups.map((group) => {
              const extension = group.versions[0];
              if (!extension) return null;
              const key = extensionKey(extension);
              return (
                <PluginCard
                  key={group.id}
                  extension={extension}
                  versionsCount={group.versions.length}
                  detailLoading={detailLoading === key}
                  toggling={togglingKey === key}
                  testing={testingKey === key}
                  onOpen={(next) => void openDetail(next)}
                  onToggle={(next) => void togglePlugin(next)}
                  onRetest={(next) => void retestPlugin(next)}
                />
              );
            })}
          </div>
        )}

        {hasActiveFilters && pluginGroups.length > 0 && visibleGroups.length > 0 && (
          <div className="extension-filter-active">
            <button type="button" className="text-link" onClick={clearFilters}>
              清除筛选
            </button>
          </div>
        )}
      </div>

      <input
        ref={fileInputRef}
        type="file"
        accept=".zip,application/zip"
        className="visually-hidden"
        tabIndex={-1}
        onChange={(event) => {
          const file = event.target.files?.[0];
          event.target.value = "";
          if (file) void inspectPath(file.name);
        }}
      />

      <PluginInstallSheet
        open={installOpen}
        inspection={inspection}
        zipPath={zipPath}
        bridge={bridge}
        onOpenChange={(open) => {
          setInstallOpen(open);
          if (!open) void onChanged();
        }}
        onInstalled={() => void onChanged()}
      />

      <ExtensionDetailSheet
        open={detailOpen}
        detail={detail}
        versions={selectedVersions}
        bridge={bridge}
        onOpenChange={(open) => {
          setDetailOpen(open);
          if (!open) void onChanged();
        }}
        onUpdated={(next) => {
          setDetail(next);
          void onChanged();
        }}
        onExtensionsChanged={onChanged}
      />
    </section>
  );
}
