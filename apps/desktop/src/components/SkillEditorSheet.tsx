import {
  ChevronDown,
  ChevronRight,
  FileText,
  Folder,
  FolderOpen,
  LockKeyhole,
  RotateCcw,
  Save,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { clsx } from "clsx";
import { toast } from "sonner";
import type { Bridge } from "../lib/bridge";
import type { SkillFileContent, SkillFileEntry, SkillSummary } from "../lib/types";
import { ExtensionIcon } from "./ExtensionBits";
import { Sheet } from "./Sheet";
import { Button, EmptyState, Spinner } from "./ui";

interface TreeNode {
  name: string;
  path: string;
  type: "dir" | "file";
  children: TreeNode[];
  file?: SkillFileEntry;
}

interface SkillEditorSheetProps {
  open: boolean;
  skill: SkillSummary | null;
  bridge: Bridge;
  onOpenChange: (open: boolean) => void;
  onSaved: () => Promise<void> | void;
}

function buildTree(files: SkillFileEntry[]): TreeNode[] {
  const root: TreeNode[] = [];
  for (const file of files) {
    const parts = file.path.split("/");
    let level = root;
    let prefix = "";
    parts.forEach((part, index) => {
      prefix = prefix ? `${prefix}/${part}` : part;
      const isFile = index === parts.length - 1;
      if (isFile) {
        level.push({ name: part, path: file.path, type: "file", children: [], file });
        return;
      }
      let directory = level.find((node) => node.type === "dir" && node.name === part);
      if (!directory) {
        directory = { name: part, path: prefix, type: "dir", children: [] };
        level.push(directory);
      }
      level = directory.children;
    });
  }
  const sortNodes = (nodes: TreeNode[]) => {
    nodes.sort((a, b) =>
      a.type === b.type ? a.name.localeCompare(b.name) : a.type === "dir" ? -1 : 1,
    );
    for (const node of nodes) sortNodes(node.children);
  };
  sortNodes(root);
  return root;
}

function FileTree({
  nodes,
  depth,
  activePath,
  collapsed,
  onToggle,
  onSelect,
}: {
  nodes: TreeNode[];
  depth: number;
  activePath: string | null;
  collapsed: Set<string>;
  onToggle: (path: string) => void;
  onSelect: (path: string) => void;
}) {
  return (
    <>
      {nodes.map((node) => {
        const indent = { paddingLeft: `${10 + depth * 14}px` };
        if (node.type === "dir") {
          const isCollapsed = collapsed.has(node.path);
          const FolderIcon = isCollapsed ? Folder : FolderOpen;
          return (
            <div key={`dir:${node.path}`}>
              <button
                type="button"
                className="skill-tree-row skill-tree-dir"
                style={indent}
                aria-expanded={!isCollapsed}
                onClick={() => onToggle(node.path)}
              >
                {isCollapsed ? <ChevronRight size={13} /> : <ChevronDown size={13} />}
                <FolderIcon size={14} />
                <span>{node.name}</span>
              </button>
              {!isCollapsed && (
                <FileTree
                  nodes={node.children}
                  depth={depth + 1}
                  activePath={activePath}
                  collapsed={collapsed}
                  onToggle={onToggle}
                  onSelect={onSelect}
                />
              )}
            </div>
          );
        }
        return (
          <button
            key={`file:${node.path}`}
            type="button"
            className={clsx("skill-tree-row", activePath === node.path && "is-active")}
            style={indent}
            title={node.path}
            onClick={() => onSelect(node.path)}
          >
            <span className="skill-tree-spacer" aria-hidden="true" />
            <FileText size={14} />
            <span>{node.name}</span>
          </button>
        );
      })}
    </>
  );
}

export function SkillEditorSheet({
  open,
  skill,
  bridge,
  onOpenChange,
  onSaved,
}: SkillEditorSheetProps) {
  const [files, setFiles] = useState<SkillFileEntry[]>([]);
  const [activePath, setActivePath] = useState<string | null>(null);
  const [content, setContent] = useState("");
  const [original, setOriginal] = useState("");
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  const [loading, setLoading] = useState(false);
  const [fileLoading, setFileLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const requestSeqRef = useRef(0);

  const tree = useMemo(() => buildTree(files), [files]);
  const readOnly = !skill?.editable;
  const dirty = content !== original;

  const readFile = async (path: string, targetSkill: SkillSummary) => {
    const seq = ++requestSeqRef.current;
    setFileLoading(true);
    try {
      const file = await bridge.request<SkillFileContent>("extensions.read_skill_file", {
        extension_id: targetSkill.id,
        version: targetSkill.extension.version,
        path,
      });
      if (seq !== requestSeqRef.current) return;
      setActivePath(path);
      setContent(file.content);
      setOriginal(file.content);
    } catch (readError) {
      if (seq === requestSeqRef.current) {
        toast.error("无法打开技能文件", {
          description: readError instanceof Error ? readError.message : String(readError),
        });
      }
    } finally {
      if (seq === requestSeqRef.current) setFileLoading(false);
    }
  };

  useEffect(() => {
    if (!open || !skill) return;
    requestSeqRef.current += 1;
    const seq = requestSeqRef.current;
    let cancelled = false;
    const load = async () => {
      setLoading(true);
      setError("");
      setFiles([]);
      setActivePath(null);
      setContent("");
      setOriginal("");
      setCollapsed(new Set());
      setFileLoading(false);
      try {
        const nextFiles = await bridge.request<SkillFileEntry[]>("extensions.skill_files", {
          extension_id: skill.id,
          version: skill.extension.version,
        });
        if (cancelled || seq !== requestSeqRef.current) return;
        setFiles(nextFiles);
        const preferred =
          nextFiles.find((file) => file.path === "SKILL.md") ?? nextFiles[0] ?? null;
        if (preferred) {
          const file = await bridge.request<SkillFileContent>("extensions.read_skill_file", {
            extension_id: skill.id,
            version: skill.extension.version,
            path: preferred.path,
          });
          if (cancelled || seq !== requestSeqRef.current) return;
          setActivePath(preferred.path);
          setContent(file.content);
          setOriginal(file.content);
        }
      } catch (loadError) {
        if (!cancelled && seq === requestSeqRef.current) {
          setError(loadError instanceof Error ? loadError.message : String(loadError));
        }
      } finally {
        if (!cancelled && seq === requestSeqRef.current) setLoading(false);
      }
    };
    void load();
    return () => {
      cancelled = true;
      requestSeqRef.current += 1;
    };
  }, [open, skill?.id, skill?.extension.version, bridge]);

  if (!skill) return null;

  const requestClose = (next: boolean) => {
    if (!next) {
      if (saving) return;
      if (dirty && !window.confirm("当前文件有未保存的修改，确定关闭吗？")) return;
    }
    onOpenChange(next);
  };

  const selectFile = (path: string) => {
    if (!skill || loading || fileLoading || saving || path === activePath) return;
    if (dirty && !window.confirm("当前文件有未保存的修改，仍要切换文件吗？")) return;
    void readFile(path, skill);
  };

  const reloadFile = () => {
    if (!skill || !activePath || fileLoading || saving) return;
    if (dirty && !window.confirm("重新加载会丢弃当前修改，确定继续吗？")) return;
    void readFile(activePath, skill);
  };

  const saveFile = async () => {
    if (!skill || !activePath || !dirty || readOnly || saving) return;
    setSaving(true);
    const seq = requestSeqRef.current;
    try {
      await bridge.request("extensions.write_skill_file", {
        extension_id: skill.id,
        version: skill.extension.version,
        path: activePath,
        content,
      });
      if (seq !== requestSeqRef.current) return;
      setOriginal(content);
      toast.success("技能文件已保存", { description: activePath });
      await onSaved();
    } catch (saveError) {
      toast.error("保存没有完成", {
        description: saveError instanceof Error ? saveError.message : String(saveError),
      });
    } finally {
      if (seq === requestSeqRef.current) setSaving(false);
    }
  };

  const footer = (
    <div className="skill-editor-footer">
      <span className={clsx("skill-editor-status", dirty && "is-dirty")}>
        {readOnly ? "只读 · 由插件管理" : saving ? "正在保存…" : dirty ? "有未保存的修改" : "已保存"}
      </span>
      <div className="skill-editor-actions">
        <Button
          variant="secondary"
          icon={<RotateCcw size={15} />}
          disabled={loading || fileLoading || saving || !activePath || readOnly}
          onClick={reloadFile}
        >
          重新加载
        </Button>
        <Button
          variant="primary"
          icon={<Save size={15} />}
          loading={saving}
          disabled={readOnly || !dirty || loading || fileLoading || !activePath}
          onClick={() => void saveFile()}
        >
          保存
        </Button>
      </div>
    </div>
  );

  return (
    <Sheet
      open={open}
      onOpenChange={requestClose}
      dismissible={!saving}
      title={skill.name}
      description={
        skill.source === "plugin"
          ? `插件：${skill.plugin_name ?? skill.extension.name} · 只读`
          : `本地技能 · ${skill.extension.version}`
      }
      icon={<ExtensionIcon type={skill.extension.type} size="lg" />}
      size="wide"
      footer={footer}
    >
      {readOnly && (
        <div className="skill-editor-readonly">
          <LockKeyhole size={15} />
          <span>这个技能由插件提供，请在插件页启用、禁用或更新插件。</span>
        </div>
      )}

      {error ? (
        <div className="skill-editor-error" role="alert">
          <strong>无法读取技能文件</strong>
          <p>{error}</p>
          <Button variant="secondary" onClick={() => onOpenChange(false)}>
            关闭
          </Button>
        </div>
      ) : loading ? (
        <div className="skill-editor-loading">
          <Spinner size={20} />
          <span>正在读取技能文件…</span>
        </div>
      ) : files.length === 0 ? (
        <EmptyState
          icon={<FileText size={24} />}
          title="没有可查看的文件"
          description="这个技能没有公开的资源文件。"
        />
      ) : (
        <div className="skill-editor-layout">
          <aside className="skill-editor-files" aria-label="技能文件树">
            <div className="skill-editor-files-heading">文件</div>
            <div className="skill-tree">
              <FileTree
                nodes={tree}
                depth={0}
                activePath={activePath}
                collapsed={collapsed}
                onToggle={(path) =>
                  setCollapsed((previous) => {
                    const next = new Set(previous);
                    if (next.has(path)) next.delete(path);
                    else next.add(path);
                    return next;
                  })
                }
                onSelect={selectFile}
              />
            </div>
          </aside>

          <section className="skill-editor-pane" aria-label="技能文件内容">
            <div className="skill-editor-pane-head">
              <code>{activePath ?? "未选择文件"}</code>
              {dirty && <span className="skill-editor-dirty">未保存</span>}
              {fileLoading && <Spinner size={13} />}
            </div>
            <textarea
              className="skill-editor-textarea"
              aria-label={activePath ? `${activePath} 内容` : "技能文件内容"}
              value={content}
              onChange={(event) => setContent(event.target.value)}
              readOnly={readOnly}
  disabled={fileLoading || saving || loading}
              spellCheck={false}
              wrap="off"
            />
          </section>
        </div>
      )}
    </Sheet>
  );
}
