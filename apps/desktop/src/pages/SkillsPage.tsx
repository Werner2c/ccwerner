import {
  BookOpen,
  ChevronDown,
  FlaskConical,
  LockKeyhole,
  PackageOpen,
  Search,
  Upload,
  X,
} from "lucide-react";
import { useMemo, useState } from "react";
import { clsx } from "clsx";
import { toast } from "sonner";
import type { Bridge } from "../lib/bridge";
import type {
  ExtensionDetail,
  ExtensionSummary,
  SkillSummary,
} from "../lib/types";
import { groupExtensions } from "../lib/format";
import { Button, EmptyState, IconButton, Spinner } from "../components/ui";
import {
  ExtensionIcon,
  ExtensionStatusPill,
} from "../components/ExtensionBits";
import { ExtensionDetailSheet } from "../components/ExtensionDetailSheet";
import { SkillEditorSheet } from "../components/SkillEditorSheet";
import { SkillUploadSheet } from "../components/SkillUploadSheet";

type SourceFilter = "all" | "local" | "plugin";
type StatusFilter = "all" | "enabled" | "disabled";

interface SkillsPageProps {
  bridge: Bridge;
  skills: SkillSummary[];
  extensions: ExtensionSummary[];
  onChanged: () => Promise<void> | void;
}

function skillKey(skill: SkillSummary): string {
  return `${skill.id}@${skill.extension.version}`;
}

function SkillCard({
  skill,
  toggling,
  testing,
  detailLoading,
  onOpenEditor,
  onOpenDetail,
  onToggle,
  onRetest,
}: {
  skill: SkillSummary;
  toggling: boolean;
  testing: boolean;
  detailLoading: boolean;
  onOpenEditor: (skill: SkillSummary) => void;
  onOpenDetail: (skill: SkillSummary) => void;
  onToggle: (skill: SkillSummary) => void;
  onRetest: (skill: SkillSummary) => void;
}) {
  const extension = skill.extension;
  const isPluginSkill = skill.source === "plugin";
  const inactive = isPluginSkill && !skill.plugin_enabled;
  const switchDisabled = toggling || testing;
  return (
    <article
      className={clsx("extension-card", extension.enabled && "is-enabled", inactive && "is-inactive")}
      onClick={() => onOpenEditor(skill)}
    >
      <div className="extension-card-top">
        <ExtensionIcon type={extension.type} size="lg" />
        <div className="extension-card-heading">
          <div className="extension-card-title-line">
            <h3 className="extension-name">{skill.name}</h3>
            <span className={clsx("extension-type-chip", `extension-type-${extension.type}`)}>
              {isPluginSkill ? (
                <>
                  <LockKeyhole size={11} />
                  插件：{skill.plugin_name ?? extension.name}
                </>
              ) : (
                "本地技能"
              )}
            </span>
          </div>
          <div className="extension-card-meta-line">
            <span className="extension-card-id">{skill.id}</span>
            <ExtensionStatusPill extension={extension} />
            {inactive && <span className="meta-chip meta-chip-warning">插件已禁用</span>}
          </div>
        </div>
        {isPluginSkill ? (
          <span className="skill-managed-lock" title="由插件管理" aria-label="由插件管理">
            <LockKeyhole size={16} />
          </span>
        ) : (
          <button
            type="button"
            role="switch"
            aria-checked={extension.enabled}
            aria-label={`${extension.enabled ? "禁用" : "启用"} ${skill.name}`}
            aria-busy={toggling}
            title={
              !extension.enabled && extension.status !== "verified"
                ? "未验证或测试失败的技能需要先在详情中确认"
                : extension.enabled
                  ? "禁用技能"
                  : "启用技能"
            }
            className={clsx("extension-switch", extension.enabled && "is-on")}
            disabled={switchDisabled}
            onClick={(event) => {
              event.stopPropagation();
              onToggle(skill);
            }}
          >
            {toggling ? (
              <Spinner size={12} />
            ) : (
              <span className="extension-switch-thumb" aria-hidden="true" />
            )}
          </button>
        )}
      </div>

      <p className="extension-card-desc">{skill.description || "没有提供描述。"}</p>

      <div className="extension-card-footer">
        <div className="extension-card-meta">
          {isPluginSkill ? (
            <span className="extension-version">{inactive ? "由插件管理" : "只读"}</span>
          ) : (
            <span className="extension-version">v{extension.version}</span>
          )}
          {!isPluginSkill && extension.needs_trust && (
            <span className="meta-chip">需信任代码</span>
          )}
          {isPluginSkill && (
            <span className="extension-card-tool-count">
              {extension.tools.length > 0 ? `插件含 ${extension.tools.length} 个工具` : "由插件提供"}
            </span>
          )}
        </div>
        <div className="extension-card-actions">
          {!isPluginSkill && (
            <IconButton
              label={`重新测试 ${skill.name}`}
              disabled={testing || toggling}
              onClick={(event) => {
                event.stopPropagation();
                onRetest(skill);
              }}
            >
              {testing ? <Spinner size={14} /> : <FlaskConical size={16} />}
            </IconButton>
          )}
          {!isPluginSkill && (
            <Button
              variant="secondary"
              size="sm"
              loading={detailLoading}
              onClick={(event) => {
                event.stopPropagation();
                onOpenDetail(skill);
              }}
            >
              详情
            </Button>
          )}
          <Button
            variant="secondary"
            size="sm"
            onClick={(event) => {
              event.stopPropagation();
              onOpenEditor(skill);
            }}
          >
            {isPluginSkill ? "查看" : "编辑"}
          </Button>
        </div>
      </div>
    </article>
  );
}

export function SkillsPage({ bridge, skills, extensions, onChanged }: SkillsPageProps) {
  const [sourceFilter, setSourceFilter] = useState<SourceFilter>("all");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  const [search, setSearch] = useState("");
  const [detail, setDetail] = useState<ExtensionDetail | null>(null);
  const [detailOpen, setDetailOpen] = useState(false);
  const [detailLoading, setDetailLoading] = useState<string | null>(null);
  const [editorSkill, setEditorSkill] = useState<SkillSummary | null>(null);
  const [editorOpen, setEditorOpen] = useState(false);
  const [uploadOpen, setUploadOpen] = useState(false);
  const [togglingKey, setTogglingKey] = useState<string | null>(null);
  const [testingKey, setTestingKey] = useState<string | null>(null);

  const query = search.trim().toLowerCase();

  const searchAndStatus = useMemo(() => {
    return skills.filter((skill) => {
      const extension = skill.extension;
      if (statusFilter === "enabled" && !extension.enabled) return false;
      if (statusFilter === "disabled" && extension.enabled) return false;
      if (!query) return true;
      return [skill.name, skill.id, skill.description, skill.plugin_name ?? ""].some((value) =>
        value.toLowerCase().includes(query),
      );
    });
  }, [skills, statusFilter, query]);

  const sourceTabs: { value: SourceFilter; label: string }[] = [
    { value: "all", label: "全部" },
    { value: "local", label: "本地技能" },
    { value: "plugin", label: "插件提供" },
  ];

  const tabCounts = useMemo(() => {
    const counts: Record<SourceFilter, number> = {
      all: searchAndStatus.length,
      local: 0,
      plugin: 0,
    };
    for (const skill of searchAndStatus) counts[skill.source] += 1;
    return counts;
  }, [searchAndStatus]);

  const visibleSkills = useMemo(() => {
    if (sourceFilter === "all") return searchAndStatus;
    return searchAndStatus.filter((skill) => skill.source === sourceFilter);
  }, [searchAndStatus, sourceFilter]);

  const hasActiveFilters =
    Boolean(search.trim()) || statusFilter !== "all" || sourceFilter !== "all";

  const clearFilters = () => {
    setSearch("");
    setStatusFilter("all");
    setSourceFilter("all");
  };

  const openEditor = (skill: SkillSummary) => {
    // Use the freshest summary from the skills list when it is available.
    setEditorSkill(skill);
    setEditorOpen(true);
  };

  const openDetail = async (skill: SkillSummary) => {
    const key = skillKey(skill);
    setDetailLoading(key);
    try {
      const next = await bridge.request<ExtensionDetail>("extensions.get", {
        extension_id: skill.extension.id,
        version: skill.extension.version,
      });
      setDetail(next);
      setDetailOpen(true);
    } catch (error) {
      toast.error("无法读取技能详情", {
        description: error instanceof Error ? error.message : String(error),
      });
    } finally {
      setDetailLoading(null);
    }
  };

  const toggleSkill = async (skill: SkillSummary) => {
    const extension = skill.extension;
    const key = skillKey(skill);
    if (togglingKey || testingKey) return;
    if (!extension.enabled && extension.status !== "verified") {
      await openDetail(skill);
      return;
    }
    setTogglingKey(key);
    try {
      if (extension.enabled) {
        await bridge.request<ExtensionDetail>("extensions.disable", {
          extension_id: extension.id,
          version: extension.version,
        });
        toast.success(`${skill.name} 已禁用`);
      } else {
        await bridge.request<ExtensionDetail>("extensions.enable", {
          extension_id: extension.id,
          version: extension.version,
          allow_unverified: false,
        });
        toast.success(`${skill.name} 已启用`);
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

  const retestSkill = async (skill: SkillSummary) => {
    const extension = skill.extension;
    const key = skillKey(skill);
    if (testingKey || togglingKey) return;
    setTestingKey(key);
    try {
      const updated = await bridge.request<ExtensionDetail>("extensions.test", {
        extension_id: extension.id,
        version: extension.version,
      });
      if (updated.status === "failed") {
        toast.error(`${skill.name} 测试仍未通过`, {
          description: "技能保持禁用，请查看详情中的失败用例。",
        });
      } else {
        toast.success(`${skill.name} 测试已完成`, {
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

  const selectedVersions = useMemo(() => {
    if (!detail) return [];
    return groupExtensions(extensions).find((group) => group.id === detail.id)?.versions ?? [];
  }, [detail, extensions]);

  return (
    <section className="page" aria-label="技能">
      <div className="page-inner page-inner-extensions">
        <header className="page-header extension-page-header">
          <div>
            <h1>技能</h1>
            <p>管理本地技能与插件提供的技能。启用后，Agent 可按任务加载 SKILL.md 及其资源。</p>
          </div>
          <Button
            variant="primary"
            pill
            icon={<Upload size={17} strokeWidth={2.2} />}
            onClick={() => setUploadOpen(true)}
          >
            上传技能
          </Button>
        </header>

        <div className="extension-toolbar">
          <div className="extension-type-tabs" role="tablist" aria-label="技能来源筛选">
            {sourceTabs.map((tab) => (
              <button
                key={tab.value}
                type="button"
                role="tab"
                aria-selected={sourceFilter === tab.value}
                className={clsx("extension-type-tab", sourceFilter === tab.value && "is-active")}
                onClick={() => setSourceFilter(tab.value)}
              >
                <span>{tab.label}</span>
                <span className="extension-type-count">{tabCounts[tab.value]}</span>
              </button>
            ))}
          </div>
          <div className="extension-toolbar-controls">
            <label className="extension-search">
              <Search size={15} aria-hidden="true" />
              <input
                type="search"
                value={search}
                onChange={(event) => setSearch(event.target.value)}
                placeholder="搜索技能…"
                aria-label="搜索技能"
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
          <span>{visibleSkills.length} 个技能</span>
          <span className="extension-list-note">本地验证通过 ≠ 安全审计通过</span>
        </div>

        {skills.length === 0 ? (
          <div className="list-card">
            <EmptyState
              icon={<BookOpen size={28} />}
              title="还没有技能"
              description="上传 AstrBot 风格原始 zip。技能只包含说明与资源，不会执行代码。"
              action={
                <Button
                  variant="primary"
                  pill
                  icon={<Upload size={16} />}
                  onClick={() => setUploadOpen(true)}
                >
                  上传技能
                </Button>
              }
            />
          </div>
        ) : visibleSkills.length === 0 ? (
          <div className="list-card">
            <EmptyState
              icon={<PackageOpen size={24} />}
              title="没有匹配的技能"
              description="尝试更换关键词或清除筛选条件。"
              action={
                <Button variant="secondary" pill onClick={clearFilters}>
                  清除筛选
                </Button>
              }
            />
          </div>
        ) : (
          <div className="extension-grid" aria-label="已安装技能">
            {visibleSkills.map((skill) => {
              const key = skillKey(skill);
              return (
                <SkillCard
                  key={skill.id}
                  skill={skill}
                  toggling={togglingKey === key}
                  testing={testingKey === key}
                  detailLoading={detailLoading === key}
                  onOpenEditor={openEditor}
                  onOpenDetail={(next) => void openDetail(next)}
                  onToggle={(next) => void toggleSkill(next)}
                  onRetest={(next) => void retestSkill(next)}
                />
              );
            })}
          </div>
        )}

        {hasActiveFilters && skills.length > 0 && visibleSkills.length > 0 && (
          <div className="extension-filter-active">
            <button type="button" className="text-link" onClick={clearFilters}>
              清除筛选
            </button>
          </div>
        )}
      </div>

      <SkillUploadSheet
        open={uploadOpen}
        bridge={bridge}
        onOpenChange={setUploadOpen}
        onUploaded={onChanged}
      />

      <SkillEditorSheet
        open={editorOpen}
        skill={editorSkill}
        bridge={bridge}
        onOpenChange={setEditorOpen}
        onSaved={onChanged}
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
