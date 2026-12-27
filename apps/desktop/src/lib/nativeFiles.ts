import { isTauriRuntime } from "./bridge";
import type { AttachmentInput } from "./types";

const ATTACHMENT_ACCEPT =
  ".png,.jpg,.jpeg,.webp,.gif,.txt,.md,.json,.yaml,.yml,.toml,.csv,.tsv,.py,.js,.jsx,.ts,.tsx,.html,.css,.xml,.sql,.sh,.ps1,.bat,.pdf,.docx,.xlsx,.pptx,text/*,image/*";

function basename(path: string): string {
  return path.split(/[\\/]/).pop() || path;
}

function readFileAsDataUrl(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(reader.error ?? new Error("读取文件失败"));
    reader.onload = () => resolve(String(reader.result ?? ""));
    reader.readAsDataURL(file);
  });
}

export async function pickAttachmentInputs(): Promise<AttachmentInput[]> {
  if (isTauriRuntime()) {
    const { open } = await import("@tauri-apps/plugin-dialog");
    const selected = await open({
      title: "选择附件",
      multiple: true,
      directory: false,
    });
    const paths =
      typeof selected === "string" ? [selected] : Array.isArray(selected) ? selected : [];
    return paths.map((path) => ({ path, name: basename(path) }));
  }
  return new Promise((resolve) => {
    const input = document.createElement("input");
    input.type = "file";
    input.multiple = true;
    input.accept = ATTACHMENT_ACCEPT;
    input.onchange = () => {
      const files = Array.from(input.files ?? []);
      void Promise.all(
        files.map(async (file) => ({
          name: file.name,
          mime_type: file.type || undefined,
          data_base64: await readFileAsDataUrl(file),
        })),
      )
        .then(resolve)
        .catch(() => resolve([]));
    };
    input.click();
  });
}

export async function pickDirectory(): Promise<string | null> {
  if (!isTauriRuntime()) return null;
  const { open } = await import("@tauri-apps/plugin-dialog");
  const selected = await open({
    title: "选择工作区",
    multiple: false,
    directory: true,
  });
  return typeof selected === "string" ? selected : null;
}
