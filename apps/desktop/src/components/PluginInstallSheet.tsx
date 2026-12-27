import {
  AlertTriangle,
  Check,
  Circle,
  FlaskConical,
  LoaderCircle,
  ShieldCheck,
  X,
} from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import { toast } from "sonner";
import type { Bridge } from "../lib/bridge";
import type { Inspection, ExtensionDetail } from "../lib/types";
import { formatDuration, extensionTypeLabel, permissionsToGrant } from "../lib/format";
import { Sheet } from "./Sheet";
import { Button } from "./ui";
import { ExtensionIcon, ExtensionTrustWarning, PermissionRow } from "./ExtensionBits";

type Stage = "confirm" | "installing" | "done" | "error";
type StepState = "complete" | "active" | "pending" | "error";

interface PluginInstallSheetProps {
  open: boolean;
  inspection: Inspection | null;
  zipPath: string;
  bridge: Bridge;
  onOpenChange: (open: boolean) => void;
  onInstalled: () => void;
}

const STEPS = ["校验插件内容", "确认权限", "执行验收测试", "完成"];

function stepIcon(state: StepState, index: number): ReactNode {
  if (state === "complete") return <Check size={13} strokeWidth={2.6} />;
  if (state === "active") return <LoaderCircle size={14} className="spin" />;
  if (state === "error") return <X size={13} strokeWidth={2.6} />;
  return <span>{index + 1}</span>;
}

export function PluginInstallSheet({
  open,
  inspection,
  zipPath,
  bridge,
  onOpenChange,
  onInstalled,
}: PluginInstallSheetProps) {
  const [stage, setStage] = useState<Stage>("confirm");
  const [permissionConsent, setPermissionConsent] = useState(false);
  const [trustConsent, setTrustConsent] = useState(false);
  const [result, setResult] = useState<ExtensionDetail | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    if (open) {
      setStage("confirm");
      setPermissionConsent(false);
      setTrustConsent(false);
      setResult(null);
      setError("");
    }
  }, [open, inspection?.archive_sha256, zipPath]);

  if (!inspection) return null;
  const { manifest, permissions, needs_trust, has_tests, dependencies_ok, dependency_issues } =
    inspection;
  const consentReady =
    (permissions.length === 0 || permissionConsent) && (!needs_trust || trustConsent);
  const canInstall = consentReady && dependencies_ok && stage === "confirm";

  const install = async () => {
    if (!consentReady) return;
    setStage("installing");
    setError("");
    try {
      const installed = await bridge.request<ExtensionDetail>("extensions.install", {
        path: zipPath,
        granted_permissions: permissionsToGrant(permissions),
        auto_enable: true,
      });
      setResult(installed);
      setStage("done");
      onInstalled();
      if (installed.status === "verified") {
        toast.success(`${installed.name} 已安装`, {
          description: installed.enabled ? "测试通过并已启用。" : "测试通过，当前保持禁用。",
        });
      } else if (installed.status === "failed") {
        toast.error(`${installed.name} 测试未通过`, {
          description: "插件已登记但保持禁用。",
        });
      } else {
        toast.warning(`${installed.name} 未验证`, {
          description: "没有通过测试的插件不会自动启用。",
        });
      }
    } catch (installError) {
      setError(installError instanceof Error ? installError.message : String(installError));
      setStage("error");
    }
  };

  const testState: StepState =
    stage === "installing"
      ? "active"
      : stage === "done"
        ? result?.status === "failed"
          ? "error"
          : "complete"
        : stage === "error"
          ? "error"
          : "pending";
  const states: StepState[] = [
    "complete",
    stage === "confirm" ? "pending" : "complete",
    testState,
    stage === "done" ? "complete" : "pending",
  ];

  const footer =
    stage === "done" ? (
      <Button variant="primary" pill onClick={() => onOpenChange(false)}>
        完成
      </Button>
    ) : stage === "error" ? (
      <div className="sheet-actions">
        <Button variant="primary" pill onClick={() => void install()}>
          重试
        </Button>
        <Button variant="secondary" pill onClick={() => onOpenChange(false)}>
          关闭
        </Button>
      </div>
    ) : (
      <div className="sheet-actions">
        <Button
          variant="primary"
          pill
          loading={stage === "installing"}
          disabled={!canInstall}
          onClick={() => void install()}
        >
          {stage === "installing" ? "正在校验并测试…" : "安装并测试"}
        </Button>
        <Button
          variant="secondary"
          pill
          disabled={stage === "installing"}
          onClick={() => onOpenChange(false)}
        >
          取消
        </Button>
      </div>
    );

  return (
    <Sheet
      open={open}
      onOpenChange={(next) => {
        if (stage === "installing" && !next) return;
        onOpenChange(next);
      }}
      dismissible={stage !== "installing"}
      title="安装插件"
      description={`${manifest.name} · ${manifest.id}@${manifest.version}`}
      icon={<ExtensionIcon type={manifest.type} size="lg" />}
      size="medium"
      footer={footer}
    >
      <div className="install-summary">
        <p>{manifest.description || "这个插件没有提供描述。"}</p>
        <div className="install-meta">
          <span>{extensionTypeLabel(manifest.type)}</span>
          <span>{inspection.file_count} 个文件</span>
          <span>{inspection.checksums_verified ? "校验和已验证" : "未提供校验和"}</span>
        </div>
      </div>

      <ol className="install-steps" aria-label="安装流程">
        {STEPS.map((label, index) => (
          <li key={label} className={`install-step step-${states[index]}`}>
            <span className="install-step-icon">{stepIcon(states[index], index)}</span>
            <span className="install-step-label">{label}</span>
          </li>
        ))}
      </ol>

      {!has_tests && (
        <div className="callout callout-warning">
          <AlertTriangle size={17} />
          <div>
            <strong>这个插件没有提供测试</strong>
            <p>安装后会被标记为「未验证」，不会自动启用，除非你明确允许未验证的插件。</p>
          </div>
        </div>
      )}
      {!dependencies_ok && (
        <div className="callout callout-danger">
          <AlertTriangle size={17} />
          <div>
            <strong>依赖检查未通过</strong>
            <ul>
              {dependency_issues.map((issue) => (
                <li key={issue}>{issue}</li>
              ))}
            </ul>
          </div>
        </div>
      )}

      {needs_trust && <ExtensionTrustWarning />}

      <section className="sheet-section">
        <div className="sheet-section-heading">
          <h3>声明的权限</h3>
          <span>{permissions.length} 项</span>
        </div>
        {permissions.length === 0 ? (
          <div className="permission-empty">
            <ShieldCheck size={18} />
            这个插件不请求文件、网络或命令权限。
          </div>
        ) : (
          <div className="permission-list">
            {permissions.map((permission) => (
              <PermissionRow key={`${permission.id}:${permission.scope}`} permission={permission} />
            ))}
          </div>
        )}
        {permissions.length > 0 && (
          <label className="consent-check">
            <input
              type="checkbox"
              checked={permissionConsent}
              onChange={(event) => setPermissionConsent(event.target.checked)}
              disabled={stage !== "confirm"}
            />
            <span>
              <Check size={13} />
            </span>
            <em>我已了解并同意授予以上 {permissions.length} 项权限。</em>
          </label>
        )}
        {needs_trust && (
          <label className="consent-check">
            <input
              type="checkbox"
              checked={trustConsent}
              onChange={(event) => setTrustConsent(event.target.checked)}
              disabled={stage !== "confirm"}
            />
            <span>
              <Check size={13} />
            </span>
            <em>我信任此插件里的 Python 代码，并理解子进程隔离不是操作系统沙箱。</em>
          </label>
        )}
      </section>

      {inspection.tools.length > 0 && (
        <section className="sheet-section">
          <div className="sheet-section-heading">
            <h3>提供的工具</h3>
            <span>{inspection.tools.length} 个</span>
          </div>
          <div className="plain-list">
            {inspection.tools.map((tool) => (
              <div className="plain-row" key={tool.name}>
                <code>
                  {manifest.id}__{tool.name}
                </code>
                <p>{tool.description}</p>
              </div>
            ))}
          </div>
        </section>
      )}

      {stage === "error" && (
        <div className="callout callout-danger" role="alert">
          <AlertTriangle size={17} />
          <div>
            <strong>安装没有完成</strong>
            <p>{error}</p>
          </div>
        </div>
      )}

      {stage === "done" && result && (
        <section className="install-result" aria-live="polite">
          <div className="install-result-head">
            <span className={`result-mark result-${result.status}`}>
              {result.status === "verified" ? (
                <Check size={17} strokeWidth={2.6} />
              ) : result.status === "failed" ? (
                <X size={17} strokeWidth={2.6} />
              ) : (
                <AlertTriangle size={17} />
              )}
            </span>
            <div>
              <strong>
                {result.status === "verified"
                  ? "测试通过"
                  : result.status === "failed"
                    ? "测试未通过"
                    : "未提供测试"}
              </strong>
              <p>
                {result.enabled
                  ? "插件已启用，下一次对话即可使用它提供的工具或技能。"
                  : result.status === "failed"
                    ? "插件已登记但保持禁用。修正测试后安装新版本，或重新运行测试。"
                    : "插件已安装但保持禁用。启用未验证的插件需要单独确认。"}
              </p>
            </div>
          </div>
          {result.tests?.results && result.tests.results.length > 0 && (
            <div className="test-results">
              {result.tests.results.map((test) => (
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
        </section>
      )}

      {stage === "installing" && (
        <div className="installing-note" role="status">
          <FlaskConical size={16} />
          测试在 worker 中用 mock 代替经 PluginContext 的文件、网络和 shell 调用；它不是操作系统沙箱，插件代码仍应以可信代码审查。
        </div>
      )}
      {stage === "confirm" && permissions.length === 0 && (
        <p className="sheet-footnote">
          <Circle size={7} fill="currentColor" strokeWidth={0} aria-hidden="true" />
          没有声明权限的插件仍然会在安装时运行它自带的测试。
        </p>
      )}
    </Sheet>
  );
}
