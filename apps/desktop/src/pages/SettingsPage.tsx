import {
  Check,
  FolderOpen,
  KeyRound,
  Pencil,
  PlugZap,
  Plus,
  ShieldAlert,
  Trash2,
} from "lucide-react";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import type { Bridge, BridgeMode } from "../lib/bridge";
import type { HelloInfo, ModelSettings, Provider, ThemePreference } from "../lib/types";
import { pickDirectory } from "../lib/nativeFiles";
import { Button, IconButton, SegmentedControl, StatusPill } from "../components/ui";
import { ConfirmSheet } from "../components/ConfirmSheet";
import { ProviderSheet } from "../components/ProviderSheet";

interface SettingsPageProps {
  bridge: Bridge;
  settings: ModelSettings | null;
  hello: HelloInfo | null;
  mode: BridgeMode;
  theme: ThemePreference;
  onThemeChange: (theme: ThemePreference) => void;
  onSettingsUpdated: (settings: ModelSettings) => void;
}

export function SettingsPage({
  bridge,
  settings,
  hello,
  mode,
  theme,
  onThemeChange,
  onSettingsUpdated,
}: SettingsPageProps) {
  const [providerSheetOpen, setProviderSheetOpen] = useState(false);
  const [editingProvider, setEditingProvider] = useState<Provider | null>(null);
  const [deleteProvider, setDeleteProvider] = useState<Provider | null>(null);
  const [providerBusy, setProviderBusy] = useState(false);
  const [testingProviderId, setTestingProviderId] = useState<string | null>(null);
  const [workspaceBusy, setWorkspaceBusy] = useState(false);
  const [reasoningBusy, setReasoningBusy] = useState(false);
  const [lcStreamChunkTimeout, setLcStreamChunkTimeout] = useState("");
  const [lcTimeout, setLcTimeout] = useState("");
  const [lcMaxRetries, setLcMaxRetries] = useState("");
  const [lcStreamUsage, setLcStreamUsage] = useState(false);
  const [lcBusy, setLcBusy] = useState(false);

  useEffect(() => {
    const langchain = settings?.langchain;
    if (!langchain) return;
    setLcStreamChunkTimeout(
      langchain.stream_chunk_timeout == null ? "" : String(langchain.stream_chunk_timeout),
    );
    setLcTimeout(langchain.timeout == null ? "" : String(langchain.timeout));
    setLcMaxRetries(langchain.max_retries == null ? "" : String(langchain.max_retries));
    setLcStreamUsage(langchain.stream_usage ?? false);
  }, [
    settings?.langchain?.stream_chunk_timeout,
    settings?.langchain?.timeout,
    settings?.langchain?.max_retries,
    settings?.langchain?.stream_usage,
  ]);

  const providers = settings?.providers ?? [];
  const envOverride = settings?.env_override ?? false;
  const defaultWorkspace = settings?.default_workspace ?? hello?.workspace ?? "—";

  const openNewProvider = () => {
    setEditingProvider(null);
    setProviderSheetOpen(true);
  };

  const openEditProvider = (provider: Provider) => {
    setEditingProvider(provider);
    setProviderSheetOpen(true);
  };

  const setDefaultProvider = async (provider: Provider) => {
    try {
      const view = await bridge.request<ModelSettings>("providers.set_default", {
        provider_id: provider.id,
      });
      onSettingsUpdated(view);
      toast.success(`已将 ${provider.name} 设为默认提供商`);
    } catch (error) {
      toast.error("设置默认提供商失败", {
        description: error instanceof Error ? error.message : String(error),
      });
    }
  };

  const testProvider = async (provider: Provider) => {
    setTestingProviderId(provider.id);
    try {
      const result = await bridge.request<{ ok: boolean; message: string; models: string[] }>(
        "providers.test",
        { provider_id: provider.id },
      );
      if (result.ok) {
        toast.success(result.message || "连接成功", {
          description: result.models.length ? result.models.join(" · ") : undefined,
        });
        onSettingsUpdated(await bridge.request<ModelSettings>("settings.get"));
      } else {
        toast.error("连接失败", { description: result.message });
      }
    } catch (error) {
      toast.error("连接失败", {
        description: error instanceof Error ? error.message : String(error),
      });
    } finally {
      setTestingProviderId(null);
    }
  };

  const confirmDeleteProvider = async () => {
    if (!deleteProvider) return;
    setProviderBusy(true);
    try {
      const view = await bridge.request<ModelSettings>("providers.delete", {
        provider_id: deleteProvider.id,
      });
      onSettingsUpdated(view);
      toast.success("提供商已删除");
      setDeleteProvider(null);
    } catch (error) {
      toast.error("删除失败", {
        description: error instanceof Error ? error.message : String(error),
      });
    } finally {
      setProviderBusy(false);
    }
  };

  const chooseDefaultWorkspace = async () => {
    setWorkspaceBusy(true);
    try {
      let selected: string | null = null;
      if (bridge.mode === "desktop") {
        selected = await pickDirectory();
      } else if (settings?.default_workspace) {
        selected = settings.default_workspace;
      }
      if (!selected) {
        if (bridge.mode !== "desktop") {
          toast.info("演示模式无法打开系统文件夹选择器");
        }
        return;
      }
      const view = await bridge.request<ModelSettings>("settings.set", {
        default_workspace: selected,
      });
      onSettingsUpdated(view);
      toast.success("默认工作区已更新");
    } catch (error) {
      toast.error("更新工作区失败", {
        description: error instanceof Error ? error.message : String(error),
      });
    } finally {
      setWorkspaceBusy(false);
    }
  };

  const changeShowReasoning = async (value: "on" | "off") => {
    setReasoningBusy(true);
    try {
      const view = await bridge.request<ModelSettings>("settings.set", {
        show_reasoning: value === "on",
      });
      onSettingsUpdated(view);
    } catch (error) {
      toast.error("保存思考内容设置失败", {
        description: error instanceof Error ? error.message : String(error),
      });
    } finally {
      setReasoningBusy(false);
    }
  };

  const saveLangChainSettings = async () => {
    const parseSeconds = (raw: string, label: string, allowZero: boolean): number | null => {
      const trimmed = raw.trim();
      if (!trimmed) return null;
      const value = Number(trimmed);
      if (!Number.isFinite(value) || value < (allowZero ? 0 : 1) || value > 3600) {
        throw new Error(`${label}必须是${allowZero ? " 0（关闭）或 1–3600" : " 1–3600"} 秒`);
      }
      return value;
    };
    try {
      const streamChunkTimeout = parseSeconds(lcStreamChunkTimeout, "流式内容块超时", true);
      const timeout = parseSeconds(lcTimeout, "请求超时", false);
      let maxRetries: number | null = null;
      if (lcMaxRetries.trim()) {
        const parsed = Number(lcMaxRetries);
        if (!Number.isInteger(parsed) || parsed < 0 || parsed > 10) {
          throw new Error("最大重试次数必须是 0–10 的整数");
        }
        maxRetries = parsed;
      }
      setLcBusy(true);
      const view = await bridge.request<ModelSettings>("settings.set", {
        langchain: {
          stream_chunk_timeout: streamChunkTimeout,
          timeout,
          max_retries: maxRetries,
          stream_usage: lcStreamUsage,
        },
      });
      onSettingsUpdated(view);
      toast.success("LangChain 请求设置已保存", {
        description: "新设置会从下一次模型调用开始生效。",
      });
    } catch (error) {
      toast.error("LangChain 请求设置未保存", {
        description: error instanceof Error ? error.message : String(error),
      });
    } finally {
      setLcBusy(false);
    }
  };

  return (
    <section className="page" aria-label="设置">
      <div className="page-inner page-inner-narrow">
        <header className="page-header">
          <div>
            <h1>设置</h1>
            <p>模型提供商、权限提示、外观与本地存储位置。</p>
          </div>
        </header>

        <div className="settings-group-title">
          <h2>模型提供商</h2>
          <p>
            支持多个 OpenAI 兼容提供商，例如 DeepSeek API、通义千问兼容网关或本地 Ollama / vLLM。
            所有请求都使用所选提供商的模型。
          </p>
        </div>

        {envOverride && (
          <div className="callout callout-warning">
            <ShieldAlert size={17} />
            <div>
              <strong>环境变量正在覆盖部分设置</strong>
              <p>CCWERNER_BASE_URL、CCWERNER_MODEL 或 CCWERNER_API_KEY 的优先级高于界面设置。</p>
            </div>
          </div>
        )}

        <div className="provider-list">
          {providers.map((provider) => (
            <article key={provider.id} className="provider-card">
              <div className="provider-card-main">
                <div className="provider-card-heading">
                  <span className="provider-icon">
                    <PlugZap size={18} />
                  </span>
                  <div>
                    <div className="provider-title-row">
                      <h3>{provider.name}</h3>
                      {provider.is_default && <StatusPill tone="success">默认</StatusPill>}
                    </div>
                    <code className="provider-model">{provider.model}</code>
                  </div>
                </div>
                <p className="provider-url">{provider.base_url}</p>
                <div className="provider-meta">
                  {provider.api_key_present ? (
                    <StatusPill tone="success">API Key 已配置</StatusPill>
                  ) : (
                    <StatusPill tone="warning">API Key 未配置</StatusPill>
                  )}
                  <span className="meta-chip">
                    Temperature {Number(provider.temperature).toFixed(1)}
                  </span>
                  <span className="meta-chip">
                    输出 {Number(provider.max_output_tokens).toLocaleString()} tokens
                  </span>
                  <span className="meta-chip">
                    上下文 {Number(provider.max_context_tokens).toLocaleString()} tokens
                  </span>
                  <span className="meta-chip">
                    {provider.supports_vision ? "支持图片" : "仅文本"}
                  </span>
                </div>
              </div>
              <div className="provider-card-actions">
                {!provider.is_default && (
                  <Button variant="ghost" size="sm" onClick={() => void setDefaultProvider(provider)}>
                    设为默认
                  </Button>
                )}
                <Button
                  variant="ghost"
                  size="sm"
                  icon={<PlugZap size={14} />}
                  loading={testingProviderId === provider.id}
                  onClick={() => void testProvider(provider)}
                >
                  测试连接
                </Button>
                <IconButton label={`编辑 ${provider.name}`} onClick={() => openEditProvider(provider)}>
                  <Pencil size={15} />
                </IconButton>
                <IconButton
                  label={`删除 ${provider.name}`}
                  onClick={() => setDeleteProvider(provider)}
                  disabled={providers.length <= 1}
                >
                  <Trash2 size={15} />
                </IconButton>
              </div>
            </article>
          ))}
        </div>

        <div className="form-actions">
          <Button variant="secondary" pill icon={<Plus size={16} />} onClick={openNewProvider}>
            添加模型提供商
          </Button>
        </div>

        <div className="settings-group-title">
          <h2>LangChain 请求参数</h2>
          <p>
            全局作用于所有模型提供商。保存后从下一次模型调用开始生效；留空时读取环境变量，再回退到默认值。
          </p>
        </div>
        <div className="form-card form-card-compact">
          <label className="form-row">
            <span className="form-label">
              <strong>流式内容块超时（秒）</strong>
              <em>相邻内容 chunk 的最长等待；0 关闭该超时，留空跟随环境变量/默认 300 秒</em>
            </span>
            <input
              className="text-input text-input-small"
              type="number"
              min="0"
              max="3600"
              step="1"
              value={lcStreamChunkTimeout}
              onChange={(event) => setLcStreamChunkTimeout(event.target.value)}
              placeholder="默认 300；0 关闭"
              disabled={lcBusy}
            />
          </label>
          <label className="form-row">
            <span className="form-label">
              <strong>请求超时（秒）</strong>
              <em>单次模型请求的总超时；留空跟随环境变量/默认 120 秒</em>
            </span>
            <input
              className="text-input text-input-small"
              type="number"
              min="1"
              max="3600"
              step="1"
              value={lcTimeout}
              onChange={(event) => setLcTimeout(event.target.value)}
              placeholder="默认 120"
              disabled={lcBusy}
            />
          </label>
          <label className="form-row">
            <span className="form-label">
              <strong>最大重试次数</strong>
              <em>0–10 的整数；留空跟随环境变量/默认 2 次</em>
            </span>
            <input
              className="text-input text-input-small"
              type="number"
              min="0"
              max="10"
              step="1"
              value={lcMaxRetries}
              onChange={(event) => setLcMaxRetries(event.target.value)}
              placeholder="默认 2"
              disabled={lcBusy}
            />
          </label>
          <div className="form-row form-row-inline">
            <span className="form-label">
              <strong>流式 usage 元数据</strong>
              <em>部分本地 OpenAI 兼容服务不支持；默认关闭</em>
            </span>
            <label className="check-row">
              <input
                type="checkbox"
                checked={lcStreamUsage}
                onChange={(event) => setLcStreamUsage(event.target.checked)}
                disabled={lcBusy}
              />
              <span>{lcStreamUsage ? "已启用" : "未启用"}</span>
              {lcStreamUsage && <Check size={14} />}
            </label>
          </div>
          <div className="form-actions form-actions-inline">
            <Button
              variant="primary"
              size="sm"
              loading={lcBusy}
              onClick={() => void saveLangChainSettings()}
            >
              保存请求设置
            </Button>
          </div>
          <p className="settings-demo-note">
            优先级：此处保存值 &gt; 环境变量 &gt; 默认值。环境变量：
            <code>LANGCHAIN_OPENAI_STREAM_CHUNK_TIMEOUT_S</code>、
            <code>CCWERNER_LANGCHAIN_TIMEOUT_S</code>、
            <code>CCWERNER_LANGCHAIN_MAX_RETRIES</code>、
            <code>CCWERNER_LANGCHAIN_STREAM_USAGE</code>。
          </p>
        </div>

        <div className="settings-group-title">
          <h2>对话显示</h2>
          <p>思考内容来自提供商返回的 reasoning_content，不会伪造；隐藏只影响显示，不删除已保存的内容。</p>
        </div>
        <div className="form-card form-card-compact">
          <div className="form-row form-row-inline">
            <span className="form-label">
              <strong>显示思考过程</strong>
              <em>在助手回答上方显示可折叠的“思考过程”</em>
            </span>
            <SegmentedControl
              label="显示思考过程"
              value={settings?.show_reasoning === false ? "off" : "on"}
              onChange={(value) => {
                if (reasoningBusy) return;
                if ((value === "on") !== Boolean(settings?.show_reasoning)) {
                  void changeShowReasoning(value);
                }
              }}
              options={[
                { value: "on", label: "显示" },
                { value: "off", label: "隐藏" },
              ]}
            />
          </div>
        </div>

        <div className="settings-group-title">
          <h2>外观</h2>
          <p>默认跟随系统。切换只影响这个界面，不会改变系统主题。</p>
        </div>
        <div className="form-card form-card-compact">
          <div className="form-row form-row-inline">
            <span className="form-label">
              <strong>界面主题</strong>
              <em>黑白灰为主色，状态色只用于表达状态</em>
            </span>
            <SegmentedControl
              label="界面主题"
              value={theme}
              onChange={(value) => onThemeChange(value as ThemePreference)}
              options={[
                { value: "system", label: "跟随系统" },
                { value: "light", label: "浅色" },
                { value: "dark", label: "深色" },
              ]}
            />
          </div>
        </div>

        <div className="settings-group-title">
          <h2>工作区与数据</h2>
          <p>
            每个会话可以使用独立工作区；新会话默认使用这里设置的全局工作区。技能、插件、会话和运行记录保存在数据目录。
          </p>
        </div>
        <div className="form-card form-card-compact">
          <div className="path-row">
            <span className="path-icon">
              <FolderOpen size={17} />
            </span>
            <div className="path-main">
              <span className="path-label">默认工作区</span>
              <code>{defaultWorkspace}</code>
            </div>
            <Button
              variant="ghost"
              size="sm"
              loading={workspaceBusy}
              onClick={() => void chooseDefaultWorkspace()}
            >
              更改
            </Button>
          </div>
          <div className="path-row">
            <span className="path-icon">
              <FolderOpen size={17} />
            </span>
            <div className="path-main">
              <span className="path-label">数据目录</span>
              <code>{hello?.data_dir ?? "—"}</code>
            </div>
          </div>
          <div className="path-row">
            <span className="path-icon">
              <KeyRound size={17} />
            </span>
            <div className="path-main">
              <span className="path-label">版本</span>
              <code>CCWerner {hello?.version ?? "0.2.0"}</code>
            </div>
          </div>
        </div>

        <div className="security-note">
          <ShieldAlert size={18} />
          <div>
            <strong>安全边界</strong>
            <p>
              Python 插件运行在独立 worker 进程中，但子进程隔离不是操作系统沙箱。权限代理约束经过{" "}
              <code>PluginContext</code>{" "}
              的调用并记录审计，不能阻止插件代码直接访问操作系统；“完全权限”也不会扩大插件的声明范围。
              请只安装你信任的代码包。
            </p>
          </div>
        </div>

        {mode === "demo" && (
          <p className="settings-demo-note">
            当前是浏览器演示模式，设置只保存在页面内存中；真实桌面端会把 API Key 写入 Windows 凭据管理器。
          </p>
        )}
      </div>

      <ProviderSheet
        bridge={bridge}
        provider={editingProvider}
        open={providerSheetOpen}
        onOpenChange={setProviderSheetOpen}
        onSaved={onSettingsUpdated}
      />
      <ConfirmSheet
        open={deleteProvider != null}
        onOpenChange={(open) => {
          if (!open) setDeleteProvider(null);
        }}
        title="删除模型提供商？"
        description={
          deleteProvider
            ? `将删除“${deleteProvider.name}”及其凭据；使用该提供商的会话会回退到默认提供商。`
            : ""
        }
        confirmLabel="删除"
        busy={providerBusy}
        onConfirm={() => void confirmDeleteProvider()}
      />
    </section>
  );
}
