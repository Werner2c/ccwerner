import {
  AlertTriangle,
  Check,
  FileArchive,
  LoaderCircle,
  Upload,
  X,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { clsx } from "clsx";
import { toast } from "sonner";
import type { Bridge } from "../lib/bridge";
import type { ExtensionDetail, SkillArchiveInspection } from "../lib/types";
import { Sheet } from "./Sheet";
import { Button } from "./ui";

interface SkillUploadSheetProps {
  open: boolean;
  bridge: Bridge;
  onOpenChange: (open: boolean) => void;
  onUploaded: () => Promise<void> | void;
}

type UploadStatus = "validating" | "ready" | "invalid" | "installing" | "installed" | "error";

interface UploadEntry {
  id: string;
  path: string;
  name: string;
  status: UploadStatus;
  message: string;
  skills: SkillArchiveInspection["skills"];
}

function baseName(path: string): string {
  return path.split(/[\\/]/).pop() || path;
}

function isZip(path: string): boolean {
  return path.toLowerCase().endsWith(".zip");
}

const STATUS_LABELS: Record<UploadStatus, string> = {
  validating: "校验中",
  ready: "可安装",
  invalid: "校验失败",
  installing: "安装中",
  installed: "已安装",
  error: "安装失败",
};

export function SkillUploadSheet({
  open,
  bridge,
  onOpenChange,
  onUploaded,
}: SkillUploadSheetProps) {
  const [entries, setEntries] = useState<UploadEntry[]>([]);
  const [dragging, setDragging] = useState(false);
  const [installing, setInstalling] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const seqRef = useRef(0);
  const addPathsRef = useRef<(paths: string[]) => void>(() => undefined);

  useEffect(() => {
    if (open) {
      setEntries([]);
      setDragging(false);
      setInstalling(false);
    }
  }, [open]);

  const addPaths = (inputPaths: string[]) => {
    const zips = inputPaths.filter(isZip);
    if (zips.length !== inputPaths.length) {
      toast.warning("已忽略非 zip 文件", {
        description: "技能只接受 AstrBot 风格原始 zip 压缩包。",
      });
    }
    if (zips.length === 0) return;
    const known = new Set(entries.map((entry) => entry.path.toLowerCase()));
    const fresh: string[] = [];
    for (const path of zips) {
      const key = path.toLowerCase();
      if (known.has(key)) continue;
      known.add(key);
      fresh.push(path);
    }
    if (fresh.length < zips.length) {
      toast.info("已忽略重复选择的文件");
    }
    if (fresh.length === 0) return;
    const nextEntries: UploadEntry[] = fresh.map((path) => {
      seqRef.current += 1;
      return {
        id: `skill-upload-${seqRef.current}`,
        path,
        name: baseName(path),
        status: "validating",
        message: "正在校验 SKILL.md 和技能目录…",
        skills: [],
      };
    });
    setEntries((previous) => [...previous, ...nextEntries]);
    for (const entry of nextEntries) {
      void bridge
        .request<SkillArchiveInspection>("extensions.inspect_skill", { path: entry.path })
        .then((inspection) => {
          const names = inspection.skills.map((skill) => skill.name);
          setEntries((previous) =>
            previous.map((item) =>
              item.id === entry.id
                ? {
                    ...item,
                    status: "ready",
                    skills: inspection.skills,
                    message:
                      names.length === 1
                        ? `可安装技能：${names[0]}`
                        : `可安装 ${names.length} 个技能：${names.join("、")}`,
                  }
                : item,
            ),
          );
        })
        .catch((error: unknown) => {
          setEntries((previous) =>
            previous.map((item) =>
              item.id === entry.id
                ? {
                    ...item,
                    status: "invalid",
                    message: error instanceof Error ? error.message : String(error),
                  }
                : item,
            ),
          );
        });
    }
  };
  addPathsRef.current = addPaths;

  useEffect(() => {
    if (!open || bridge.mode !== "desktop") return;
    let cancelled = false;
    let unlisten: (() => void) | undefined;
    void (async () => {
      try {
        const { getCurrentWebview } = await import("@tauri-apps/api/webview");
        if (cancelled) return;
        unlisten = await getCurrentWebview().onDragDropEvent((event) => {
          if (event.payload.type === "enter") {
            setDragging(true);
          } else if (event.payload.type === "over") {
            setDragging(true);
          } else if (event.payload.type === "leave") {
            setDragging(false);
          } else if (event.payload.type === "drop") {
            setDragging(false);
            const paths = event.payload.paths;
            const zips = paths.filter(isZip);
            if (zips.length > 0) addPathsRef.current(zips);
            if (paths.length > 0 && zips.length === 0) {
              toast.warning("请拖入 zip 文件");
            }
          }
        });
      } catch (error) {
        console.warn("drag and drop is unavailable", error);
      }
    })();
    return () => {
      cancelled = true;
      unlisten?.();
    };
  }, [open, bridge.mode]);

  const pickFiles = async () => {
    if (installing) return;
    if (bridge.mode === "desktop") {
      try {
        const { open: openDialog } = await import("@tauri-apps/plugin-dialog");
        const selected = await openDialog({
          title: "选择技能压缩包",
          multiple: true,
          directory: false,
          filters: [{ name: "AstrBot 技能压缩包", extensions: ["zip"] }],
        });
        const paths =
          typeof selected === "string"
            ? [selected]
            : Array.isArray(selected)
              ? selected.filter((value): value is string => typeof value === "string")
              : [];
        if (paths.length > 0) addPaths(paths);
      } catch (error) {
        toast.error("无法打开文件选择器", {
          description: error instanceof Error ? error.message : String(error),
        });
      }
      return;
    }
    fileInputRef.current?.click();
  };

  const readyEntries = entries.filter((entry) => entry.status === "ready");
  const validating = entries.some((entry) => entry.status === "validating");
  const allDone =
    entries.length > 0 && !validating && !installing && readyEntries.length === 0;

  const install = async () => {
    if (installing || validating || readyEntries.length === 0) return;
    setInstalling(true);
    let changed = false;
    for (const entry of readyEntries) {
      setEntries((previous) =>
        previous.map((item) =>
          item.id === entry.id
            ? { ...item, status: "installing", message: "正在安装技能…" }
            : item,
        ),
      );
      try {
        const result = await bridge.request<{ installed: ExtensionDetail[] }>(
          "extensions.install_skill",
          { path: entry.path },
        );
        const names = result.installed.map((extension) => extension.name);
        changed = true;
        setEntries((previous) =>
          previous.map((item) =>
            item.id === entry.id
              ? {
                  ...item,
                  status: "installed",
                  message:
                    names.length === 1
                      ? `已安装：${names[0]}`
                      : `已安装 ${names.length} 个技能：${names.join("、")}`,
                }
              : item,
          ),
        );
      } catch (error) {
        setEntries((previous) =>
          previous.map((item) =>
            item.id === entry.id
              ? {
                  ...item,
                  status: "error",
                  message: error instanceof Error ? error.message : String(error),
                }
              : item,
          ),
        );
      }
    }
    setInstalling(false);
    if (changed) await onUploaded();
  };

  const requestClose = (next: boolean) => {
    if (!next && installing) return;
    onOpenChange(next);
  };

  const footer = installing ? (
    <div className="sheet-actions">
      <Button variant="primary" pill loading>
        正在安装…
      </Button>
      <Button variant="secondary" pill disabled>
        取消
      </Button>
    </div>
  ) : validating ? (
    <div className="sheet-actions">
      <Button variant="primary" pill disabled>
        校验中…
      </Button>
      <Button variant="secondary" pill onClick={() => onOpenChange(false)}>
        取消
      </Button>
    </div>
  ) : readyEntries.length > 0 ? (
    <div className="sheet-actions">
      <Button variant="primary" pill onClick={() => void install()}>
        开始安装（{readyEntries.length}）
      </Button>
      <Button variant="secondary" pill onClick={() => onOpenChange(false)}>
        关闭
      </Button>
    </div>
  ) : allDone ? (
    <div className="sheet-actions">
      <Button variant="primary" pill onClick={() => onOpenChange(false)}>
        完成
      </Button>
      <Button variant="secondary" pill onClick={() => void pickFiles()}>
        继续添加
      </Button>
    </div>
  ) : (
    <div className="sheet-actions">
      <Button variant="primary" pill disabled>
        开始安装
      </Button>
      <Button variant="secondary" pill onClick={() => onOpenChange(false)}>
        关闭
      </Button>
    </div>
  );

  return (
    <Sheet
      open={open}
      onOpenChange={requestClose}
      dismissible={!installing}
      title="上传技能"
      description="批量导入 AstrBot 风格原始 zip；每个 zip 可包含一个或多个 SKILL.md 技能。"
      icon={<Upload size={20} />}
      size="medium"
      footer={footer}
    >
      <div
        className={clsx("skill-upload-dropzone", dragging && "is-dragging")}
        role="button"
        tabIndex={0}
        aria-label="拖拽或选择技能 zip 文件"
        onClick={() => void pickFiles()}
        onKeyDown={(event) => {
          if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            void pickFiles();
          }
        }}
        onDragEnter={(event) => {
          event.preventDefault();
          setDragging(true);
        }}
        onDragOver={(event) => {
          event.preventDefault();
          setDragging(true);
        }}
        onDragLeave={(event) => {
          event.preventDefault();
          setDragging(false);
        }}
        onDrop={(event) => {
          event.preventDefault();
          setDragging(false);
          const files = Array.from(event.dataTransfer.files ?? []);
          const names = files.map((file) => file.name);
          const zips = names.filter(isZip);
          if (zips.length > 0) addPaths(zips);
          if (names.length > 0 && zips.length === 0) {
            toast.warning("请拖入 zip 文件");
          }
        }}
      >
        <span className="skill-upload-dropzone-icon" aria-hidden="true">
          <Upload size={22} />
        </span>
        <strong>{dragging ? "松开即可添加 zip" : "拖拽 zip 到这里，或点击选择文件"}</strong>
        <span>支持一次选择多个压缩包，自动校验 SKILL.md 与目录结构；同名本地技能会被更新。</span>
      </div>

      {entries.length > 0 && (
        <div className="skill-upload-list" aria-live="polite">
          {entries.map((entry) => (
            <div className={clsx("skill-upload-item", `is-${entry.status}`)} key={entry.id}>
              <span className="skill-upload-file-icon" aria-hidden="true">
                <FileArchive size={18} />
              </span>
              <div className="skill-upload-item-main">
                <div className="skill-upload-item-title">
                  <strong title={entry.path}>{entry.name}</strong>
                  <span className={clsx("skill-upload-status", `is-${entry.status}`)}>
                    {entry.status === "validating" || entry.status === "installing" ? (
                      <LoaderCircle size={12} className="spin" />
                    ) : entry.status === "ready" || entry.status === "installed" ? (
                      <Check size={12} />
                    ) : entry.status === "invalid" || entry.status === "error" ? (
                      <X size={12} />
                    ) : (
                      <AlertTriangle size={12} />
                    )}
                    {STATUS_LABELS[entry.status]}
                  </span>
                </div>
                <p>{entry.message}</p>
                {entry.status === "ready" && entry.skills.length > 0 && (
                  <div className="skill-upload-preview">
                    {entry.skills.map((skill) => (
                      <span key={`${entry.id}:${skill.id}`}>{skill.name}</span>
                    ))}
                  </div>
                )}
              </div>
            </div>
          ))}
        </div>
      )}

      <input
        ref={fileInputRef}
        type="file"
        accept=".zip,application/zip"
        multiple
        className="visually-hidden"
        tabIndex={-1}
        onChange={(event) => {
          const files = Array.from(event.target.files ?? []);
          event.target.value = "";
          if (files.length > 0) addPaths(files.map((file) => file.name));
        }}
      />
    </Sheet>
  );
}
