import {
  Check,
  FlaskConical,
  Power,
  RefreshCw,
  RotateCcw,
  Trash2,
  X,
} from "lucide-react";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import { clsx } from "clsx";
import type { Bridge } from "../lib/bridge";
import type { ExtensionDetail, ExtensionSummary } from "../lib/types";
import {
  formatDate,
  formatDuration,
  extensionTypeLabel,
  shortHash,
} from "../lib/format";
import { Sheet } from "./Sheet";
import { Button, KeyValue } from "./ui";
import {
  ExtensionEnabledPill,
  ExtensionIcon,
  ExtensionStatusPill,
  PermissionRow,
} from "./ExtensionBits";

interface ExtensionDetailSheetProps {
  open: boolean;
  detail: ExtensionDetail | null;
  versions: ExtensionSummary[];
  bridge: Bridge;
  onOpenChange: (open: boolean) => void;
  onUpdated: (detail: ExtensionDetail) => void;
  onExtensionsChanged: () => Promise<void> | void;
}

export function ExtensionDetailSheet({
  open,
  detail,
  versions,
  bridge,
  onOpenChange,
  onUpdated,
  onExtensionsChanged,
}: ExtensionDetailSheetProps) {
  const [busy, setBusy] = useState<string | null>(null);
  const [allowUnverified, setAllowUnverified] = useState(false);
  const [confirmUninstall, setConfirmUninstall] = useState(false);

  useEffect(() => {
    setAllowUnverified(false);
    setConfirmUninstall(false);
    setBusy(null);
  }, [detail?.id, detail?.version, open]);

  if (!detail) return null;
  const noun = detail.type === "skill" ? "技能" : "插件";

  const tests = detail.tests?.results ?? [];
  const unverified = detail.status === "unverified";
  const failed = detail.status === "failed";
  const canEnable = !detail.enabled && !failed && (!unverified || allowUnverified);
  const currentManifestTests = detail.manifest?.tests?.length ?? 0;

  const run = async (
    key: string,
    action: () => Promise<ExtensionDetail>,
    successMessage: string,
    onSuccess?: () => void,
  ) => {
    setConfirmUninstall(false);
    setBusy(key);
    try {
      const updated = await action();
      onUpdated(updated);
      onSuccess?.();
      toast.success(successMessage);
    } catch (error) {
      toast.error("操作没有完成", {
        description: error instanceof Error ? error.message : String(error),
      });
    } finally {
      setBusy(null);
    }
  };

  const selectVersion = async (version: string) => {
    if (version === detail.version || busy) return;
    setConfirmUninstall(false);
    setBusy("select");
    try {
      const next = await bridge.request<ExtensionDetail>("extensions.get", {
        extension_id: detail.id,
        version,
      });
      onUpdated(next);
    } catch (error) {
      toast.error("无法读取该版本", {
        description: error instanceof Error ? error.message : String(error),
      });
    } finally {
      setBusy(null);
    }
  };

  const enable = () =>
    run(
      "toggle",
      () =>
        bridge.request<ExtensionDetail>("extensions.enable", {
          extension_id: detail.id,
          version: detail.version,
          allow_unverified: allowUnverified,
        }),
      `${detail.name} 已启用`,
    );

  const disable = () =>
    run(
      "toggle",
      () =>
        bridge.request<ExtensionDetail>("extensions.disable", {
          extension_id: detail.id,
          version: detail.version,
        }),
      `${detail.name} 已禁用`,
    );

  const rerun = async () => {
    setConfirmUninstall(false);
    setBusy("test");
    try {
      const updated = await bridge.request<ExtensionDetail>("extensions.test", {
        extension_id: detail.id,
        version: detail.version,
      });
      onUpdated(updated);
      if (updated.status === "failed") {
        toast.error("测试仍未通过", { description: `${noun}保持禁用，请查看失败用例。` });
      } else {
        toast.success("测试已完成", {
          description: `${updated.tests?.passed ?? 0} 项通过，${updated.tests?.failed ?? 0} 项失败。`,
        });
      }
    } catch (error) {
      toast.error("测试没有完成", {
        description: error instanceof Error ? error.message : String(error),
      });
    } finally {
      setBusy(null);
    }
  };

  const rollback = () =>
    run(
      "rollback",
      () => bridge.request<ExtensionDetail>("extensions.rollback", { extension_id: detail.id }),
      `已回滚 ${detail.name}`,
    );

  const uninstall = async () => {
    if (!confirmUninstall) {
      setConfirmUninstall(true);
      return;
    }
    setBusy("uninstall");
    try {
      await bridge.request("extensions.uninstall", {
        extension_id: detail.id,
        version: detail.version,
      });
      setConfirmUninstall(false);
      await onExtensionsChanged();
      onOpenChange(false);
      toast.success(`${detail.name} 已卸载`, { description: "此版本的持久权限授予已一并移除。" });
    } catch (error) {
      toast.error("卸载没有完成", {
        description: error instanceof Error ? error.message : String(error),
      });
    } finally {
      setBusy(null);
    }
  };

  return (
    <Sheet
      open={open}
      onOpenChange={onOpenChange}
      dismissible={!busy}
      title={detail.name}
      description={`${detail.id}@${detail.version}`}
      icon={<ExtensionIcon type={detail.type} size="lg" />}
      size="large"
    >
      <div className="detail-topline">
        <ExtensionStatusPill extension={detail} />
        <ExtensionEnabledPill enabled={detail.enabled} />
        {detail.needs_trust && <span className="meta-chip">需信任代码</span>}
        <span className="meta-chip">{extensionTypeLabel(detail.type)}</span>
      </div>
      <p className="detail-description">{detail.description || `这个${noun}没有提供描述。`}</p>

      {versions.length > 1 && (
        <section className="sheet-section">
          <div className="sheet-section-heading">
            <h3>已安装版本</h3>
            <span>{versions.length} 个</span>
          </div>
          <div className="version-list" role="listbox" aria-label="已安装版本">
            {versions.map((version) => (
              <button
                key={version.version}
                type="button"
                role="option"
                aria-selected={version.version === detail.version}
                className={clsx("version-row", version.version === detail.version && "is-active")}
                onClick={() => void selectVersion(version.version)}
                disabled={busy != null}
              >
                <span className="version-number">v{version.version}</span>
                <ExtensionStatusPill extension={version} />
                <span className="version-enabled">{version.enabled ? "启用中" : "未启用"}</span>
              </button>
            ))}
          </div>
        </section>
      )}

      {failed && (
        <div className="callout callout-danger">
          <X size={17} />
          <div>
            <strong>测试未通过，无法启用</strong>
            <p>请查看下方失败原因。修正{noun}并安装新版本，或重新运行测试。</p>
          </div>
        </div>
      )}

      <section className="sheet-section">
        <div className="sheet-section-heading">
          <h3>状态与来源</h3>
        </div>
        <div className="kv-card">
          <KeyValue label="安装时间">{formatDate(detail.installed_at)}</KeyValue>
          <KeyValue label="归档摘要">
            <code title={detail.archive_sha256}>{shortHash(detail.archive_sha256, 16)}…</code>
          </KeyValue>
          <KeyValue label="内容摘要">
            <code title={detail.content_sha256}>{shortHash(detail.content_sha256, 16)}…</code>
          </KeyValue>
          <KeyValue label="包含技能">{detail.has_skill ? `是${detail.manifest.skill ? ` · ${detail.manifest.skill}` : ""}` : "否"}</KeyValue>
          <KeyValue label="测试清单">{currentManifestTests} 个测试文件</KeyValue>
        </div>
        <p className="detail-hint">
          归档与内容摘要在启用和启动 worker 前会重新校验；文件被改动时拒绝加载。
        </p>
      </section>

      <section className="sheet-section">
        <div className="sheet-section-heading">
          <h3>权限声明</h3>
          <span>{detail.permissions.length} 项</span>
        </div>
        {detail.permissions.length === 0 ? (
          <div className="permission-empty">这个{noun}不请求文件、网络或命令权限。</div>
        ) : (
          <div className="permission-list">
            {detail.permissions.map((permission) => (
              <PermissionRow key={`${permission.id}:${permission.scope}`} permission={permission} />
            ))}
          </div>
        )}
      </section>

      <section className="sheet-section">
        <div className="sheet-section-heading">
          <h3>提供的工具</h3>
          <span>{detail.tools.length} 个</span>
        </div>
        {detail.tools.length === 0 ? (
          <p className="detail-hint">此{noun}只包含技能指令，不注册工具。</p>
        ) : (
          <div className="plain-list">
            {detail.tools.map((tool) => (
              <div className="plain-row" key={tool.name}>
                <code>
                  {detail.id}__{tool.name}
                </code>
                <p>{tool.description}</p>
              </div>
            ))}
          </div>
        )}
      </section>

      <section className="sheet-section">
        <div className="sheet-section-heading">
          <h3>测试结果</h3>
          <span>
            {detail.tests?.passed ?? detail.test_passed} 通过 · {detail.tests?.failed ?? detail.test_failed} 失败
          </span>
        </div>
        {tests.length === 0 ? (
          <div className="permission-empty">
            <FlaskConical size={17} />
            这个版本没有提供测试，因此状态为「未验证」。
          </div>
        ) : (
          <div className="test-results test-card">
            {tests.map((test) => (
              <div className="test-result" key={test.name}>
                <span className={`test-mark ${test.status}`}>
                  {test.status === "passed" ? <Check size={12} /> : <X size={12} />}
                </span>
                <div>
                  <strong>{test.name}</strong>
                  {test.error && <p>{test.error}</p>}
                </div>
                {test.duration_ms != null && (
                  <span className="test-duration">{formatDuration(test.duration_ms)}</span>
                )}
              </div>
            ))}
          </div>
        )}
        <p className="detail-hint">
          「已验证」只表示本地验证测试通过，不等于安全审计。
        </p>
      </section>

      {unverified && !detail.enabled && !failed && (
        <label className="consent-check detail-consent">
          <input
            type="checkbox"
            checked={allowUnverified}
            onChange={(event) => setAllowUnverified(event.target.checked)}
          />
          <span>
            <Check size={13} />
          </span>
          <em>我没有测试依据，但仍要以开发模式启用这个未验证的{noun}。</em>
        </label>
      )}

      <div className="detail-actions">
        {detail.enabled ? (
          <Button
            variant="secondary"
            icon={<Power size={15} />}
            loading={busy === "toggle"}
            disabled={busy != null}
            onClick={() => void disable()}
          >
            禁用
          </Button>
        ) : (
          <Button
            variant="primary"
            icon={<Power size={15} />}
            loading={busy === "toggle"}
            disabled={busy != null || !canEnable}
            onClick={() => void enable()}
          >
            启用此版本
          </Button>
        )}
        <Button
          variant="secondary"
          icon={<RefreshCw size={15} />}
          loading={busy === "test"}
          disabled={busy != null}
          onClick={() => void rerun()}
        >
          重新运行测试
        </Button>
        {versions.length > 1 && (
          <Button
            variant="secondary"
            icon={<RotateCcw size={15} />}
            loading={busy === "rollback"}
            disabled={busy != null || !versions.some((v) => v.enabled)}
            onClick={() => void rollback()}
          >
            回滚
          </Button>
        )}
        <Button
          variant={confirmUninstall ? "danger" : "ghost"}
          icon={<Trash2 size={15} />}
          loading={busy === "uninstall"}
          disabled={busy != null}
          onClick={() => void uninstall()}
        >
          {confirmUninstall ? "再次点击确认卸载" : "卸载…"}
        </Button>
      </div>
      {confirmUninstall && (
        <p className="uninstall-hint">
          卸载会移除这个版本的文件，并撤销它在此工作区的持久授权；此操作不可撤销。
        </p>
      )}
    </Sheet>
  );
}
