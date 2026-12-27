import { Check, KeyRound, PlugZap, Save, Trash2 } from "lucide-react";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import type { Bridge } from "../lib/bridge";
import type { ModelSettings, Provider } from "../lib/types";
import { Sheet } from "./Sheet";
import { Button } from "./ui";

interface ProviderSheetProps {
  bridge: Bridge;
  provider: Provider | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onSaved: (settings: ModelSettings) => void;
}

export function ProviderSheet({
  bridge,
  provider,
  open,
  onOpenChange,
  onSaved,
}: ProviderSheetProps) {
  const [name, setName] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [model, setModel] = useState("");
  const [temperature, setTemperature] = useState("0.2");
  const [maxOutputTokens, setMaxOutputTokens] = useState("8192");
  const [maxContextTokens, setMaxContextTokens] = useState("128000");
  const [apiKey, setApiKey] = useState("");
  const [supportsVision, setSupportsVision] = useState(true);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [clearing, setClearing] = useState(false);

  useEffect(() => {
    if (!open) return;
    setName(provider?.name ?? "");
    setBaseUrl(provider?.base_url ?? "http://localhost:11434/v1");
    setModel(provider?.model ?? "");
    setTemperature(String(provider?.temperature ?? 0.2));
    setMaxOutputTokens(String(provider?.max_output_tokens ?? 8192));
    setMaxContextTokens(String(provider?.max_context_tokens ?? 128000));
    setApiKey("");
    setSupportsVision(provider?.supports_vision ?? true);
  }, [open, provider]);

  const refreshFromBridge = async () => {
    const view = await bridge.request<ModelSettings>("settings.get");
    onSaved(view);
    return view;
  };

  const save = async () => {
    const parsed = Number(temperature);
    const parsedOutput = Number(maxOutputTokens);
    const parsedContext = Number(maxContextTokens);
    if (!name.trim() || !baseUrl.trim() || !model.trim()) {
      toast.error("请填写提供商名称、Base URL 和模型");
      return;
    }
    if (Number.isNaN(parsed) || parsed < 0 || parsed > 2) {
      toast.error("Temperature 需要在 0 到 2 之间");
      return;
    }
    if (!Number.isInteger(parsedOutput) || parsedOutput < 64 || parsedOutput > 262144) {
      toast.error("输出上限需要是 64 到 262144 之间的整数");
      return;
    }
    if (!Number.isInteger(parsedContext) || parsedContext < 2048 || parsedContext > 4000000) {
      toast.error("上下文窗口需要是 2048 到 4000000 之间的整数");
      return;
    }
    if (parsedContext - parsedOutput < 1024) {
      toast.error("上下文窗口必须比输出上限至少多 1024 tokens，为输入留出空间");
      return;
    }
    setSaving(true);
    try {
      const payload: Record<string, unknown> = {
        name: name.trim(),
        base_url: baseUrl.trim(),
        model: model.trim(),
        temperature: parsed,
        max_output_tokens: parsedOutput,
        max_context_tokens: parsedContext,
        supports_vision: supportsVision,
      };
      if (apiKey.trim()) payload.api_key = apiKey.trim();
      let view: ModelSettings;
      if (provider) {
        view = await bridge.request<ModelSettings>("providers.update", {
          provider_id: provider.id,
          ...payload,
        });
      } else {
        view = await bridge.request<ModelSettings>("providers.create", payload);
      }
      onSaved(view);
      setApiKey("");
      toast.success(provider ? "提供商已更新" : "提供商已添加");
      onOpenChange(false);
    } catch (error) {
      toast.error("保存失败", {
        description: error instanceof Error ? error.message : String(error),
      });
    } finally {
      setSaving(false);
    }
  };

  const test = async () => {
    if (!provider) {
      toast.info("请先保存提供商，再测试连接");
      return;
    }
    setTesting(true);
    try {
      const result = await bridge.request<{ ok: boolean; message: string; models: string[] }>(
        "providers.test",
        { provider_id: provider.id },
      );
      if (result.ok) {
        toast.success(result.message || "连接成功", {
          description: result.models.length ? result.models.join(" · ") : undefined,
        });
      } else {
        toast.error("连接失败", { description: result.message });
      }
      await refreshFromBridge();
    } catch (error) {
      toast.error("连接失败", {
        description: error instanceof Error ? error.message : String(error),
      });
    } finally {
      setTesting(false);
    }
  };

  const clearKey = async () => {
    if (!provider) return;
    setClearing(true);
    try {
      const view = await bridge.request<ModelSettings>("providers.update", {
        provider_id: provider.id,
        api_key: "",
      });
      onSaved(view);
      setApiKey("");
      toast.success("已清除该提供商的 API Key");
    } catch (error) {
      toast.error("清除失败", {
        description: error instanceof Error ? error.message : String(error),
      });
    } finally {
      setClearing(false);
    }
  };

  return (
    <Sheet
      open={open}
      onOpenChange={(next) => {
        if (!saving) onOpenChange(next);
      }}
      title={provider ? "编辑模型提供商" : "添加模型提供商"}
      description="兼容 OpenAI Chat Completions 的服务都可以作为提供商；API Key 只保存在本机凭据管理器。"
      icon={<PlugZap size={22} />}
      size="large"
      footer={
        <>
          <Button
            variant="secondary"
            icon={<PlugZap size={15} />}
            loading={testing}
            disabled={saving}
            onClick={() => void test()}
          >
            测试连接
          </Button>
          <Button
            variant="primary"
            icon={<Save size={16} />}
            loading={saving}
            onClick={() => void save()}
          >
            保存
          </Button>
        </>
      }
    >
      <form
        className="form-card form-card-compact provider-form"
        onSubmit={(event) => {
          event.preventDefault();
          void save();
        }}
      >
        <label className="form-row">
          <span className="form-label">
            <strong>名称</strong>
            <em>显示在模型菜单与设置列表中</em>
          </span>
          <input
            className="text-input"
            value={name}
            onChange={(event) => setName(event.target.value)}
            placeholder="例如：本地 Qwen"
            disabled={saving}
            autoFocus
          />
        </label>
        <label className="form-row">
          <span className="form-label">
            <strong>Base URL</strong>
            <em>OpenAI 兼容接口的根地址，通常以 /v1 结尾</em>
          </span>
          <input
            className="text-input"
            type="url"
            value={baseUrl}
            onChange={(event) => setBaseUrl(event.target.value)}
            placeholder="https://api.deepseek.com/v1"
            spellCheck={false}
            autoComplete="off"
            disabled={saving}
          />
        </label>
        <label className="form-row">
          <span className="form-label">
            <strong>默认模型</strong>
            <em>该提供商的默认模型标识；之后可从菜单切换</em>
          </span>
          <input
            className="text-input"
            value={model}
            onChange={(event) => setModel(event.target.value)}
            placeholder="deepseek-chat"
            spellCheck={false}
            autoComplete="off"
            disabled={saving}
          />
        </label>
        <label className="form-row">
          <span className="form-label">
            <strong>Temperature</strong>
            <em>0 更稳定，2 更发散；默认 0.2</em>
          </span>
          <input
            className="text-input text-input-small"
            type="number"
            min="0"
            max="2"
            step="0.1"
            value={temperature}
            onChange={(event) => setTemperature(event.target.value)}
            disabled={saving}
          />
        </label>
        <label className="form-row">
          <span className="form-label">
            <strong>输出上限</strong>
            <em>单次回复最多生成的 tokens；会同时传给模型接口并写入系统提示</em>
          </span>
          <input
            className="text-input text-input-small"
            type="number"
            min="64"
            max="262144"
            step="1"
            value={maxOutputTokens}
            onChange={(event) => setMaxOutputTokens(event.target.value)}
            disabled={saving}
          />
        </label>
        <label className="form-row">
          <span className="form-label">
            <strong>上下文窗口</strong>
            <em>模型可使用的总上下文 tokens；接近上限时自动调用模型压缩历史</em>
          </span>
          <input
            className="text-input text-input-small"
            type="number"
            min="2048"
            max="4000000"
            step="1"
            value={maxContextTokens}
            onChange={(event) => setMaxContextTokens(event.target.value)}
            disabled={saving}
          />
        </label>
        <label className="form-row">
          <span className="form-label">
            <strong>API Key</strong>
            <em>{provider?.api_key_present ? "已保存；留空保持不变" : "未配置；本地服务可以留空"}</em>
          </span>
          <div className="key-input-row">
            <span className="key-input-icon">
              <KeyRound size={16} />
            </span>
            <input
              className="text-input"
              type="password"
              value={apiKey}
              onChange={(event) => setApiKey(event.target.value)}
              placeholder={provider?.api_key_present ? "输入新密钥可替换" : "输入 API Key"}
              autoComplete="new-password"
              disabled={saving || clearing}
            />
          </div>
        </label>
        <div className="form-row form-row-inline">
          <span className="form-label">
            <strong>图片输入</strong>
            <em>模型支持视觉时启用；未启用时发送图片会被拒绝</em>
          </span>
          <label className="check-row">
            <input
              type="checkbox"
              checked={supportsVision}
              onChange={(event) => setSupportsVision(event.target.checked)}
              disabled={saving}
            />
            <span>{supportsVision ? "已启用" : "未启用"}</span>
            {supportsVision && <Check size={14} />}
          </label>
        </div>
        {provider?.api_key_present && (
          <div className="form-actions form-actions-inline">
            <Button
              variant="ghost"
              size="sm"
              icon={<Trash2 size={14} />}
              loading={clearing}
              disabled={saving}
              onClick={() => void clearKey()}
            >
              清除已保存的 API Key
            </Button>
          </div>
        )}
        <button type="submit" hidden aria-hidden="true" />
      </form>
    </Sheet>
  );
}
