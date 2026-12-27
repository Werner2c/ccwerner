"""Session-scoped file attachments and text extraction."""

from __future__ import annotations

import base64
import binascii
import io
import mimetypes
import uuid
from pathlib import Path
from typing import Any

from ccwerner.core.storage import Store, utcnow

MAX_ATTACHMENTS_PER_MESSAGE = 10
MAX_ATTACHMENT_BYTES = 10_000_000
MAX_EXTRACTED_CHARS = 60_000
MAX_TOTAL_ATTACHMENT_TEXT = 180_000

IMAGE_EXTENSIONS = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}
TEXT_EXTENSIONS = {
    ".txt",
    ".md",
    ".markdown",
    ".rst",
    ".json",
    ".jsonl",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".cfg",
    ".conf",
    ".csv",
    ".tsv",
    ".py",
    ".pyi",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".ts",
    ".tsx",
    ".html",
    ".htm",
    ".css",
    ".scss",
    ".less",
    ".xml",
    ".svg",
    ".sql",
    ".sh",
    ".bash",
    ".ps1",
    ".bat",
    ".cmd",
    ".java",
    ".kt",
    ".go",
    ".rs",
    ".c",
    ".h",
    ".cpp",
    ".hpp",
    ".cs",
    ".php",
    ".rb",
    ".lua",
    ".r",
    ".log",
    ".env",
    ".gitignore",
}
SUPPORTED_EXTENSIONS_TEXT = (
    "图片（PNG/JPEG/WebP/GIF）、文本/代码（txt/md/json/yaml/csv/常见源码）、PDF、DOCX、XLSX、PPTX"
)


class AttachmentError(Exception):
    pass


def _kind_for(name: str, mime: str) -> str:
    suffix = Path(name).suffix.lower()
    lower_mime = mime.lower()
    if suffix in IMAGE_EXTENSIONS or lower_mime.startswith("image/"):
        if lower_mime in ("image/png", "image/jpeg", "image/webp", "image/gif") or suffix in IMAGE_EXTENSIONS:
            return "image"
    if suffix == ".pdf" or lower_mime == "application/pdf":
        return "pdf"
    if suffix == ".docx" or "wordprocessingml" in lower_mime:
        return "docx"
    if suffix == ".xlsx" or "spreadsheetml" in lower_mime:
        return "xlsx"
    if suffix == ".pptx" or "presentationml" in lower_mime:
        return "pptx"
    if suffix in TEXT_EXTENSIONS or lower_mime.startswith("text/"):
        return "text"
    raise AttachmentError(
        f"不支持的附件类型：{name}。首版支持 {SUPPORTED_EXTENSIONS_TEXT}；旧版 .doc/.xls/.ppt 及音视频、其他二进制文件暂不支持。"
    )


def _clip(text: str, limit: int = MAX_EXTRACTED_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n\n[内容已截断，仅保留前 {limit} 个字符]"


def _decode_text(data: bytes, name: str) -> str:
    if b"\x00" in data[:4096]:
        raise AttachmentError(f"文件看起来是二进制内容，无法按文本读取：{name}")
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise AttachmentError(f"无法读取文本编码（支持 UTF-8 / GB18030）：{name}")


def _extract_pdf(data: bytes, name: str) -> str:
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        pages: list[str] = []
        for page in reader.pages:
            text = page.extract_text() or ""
            if text.strip():
                pages.append(text)
        result = "\n\n".join(pages)
    except Exception as exc:  # noqa: BLE001
        raise AttachmentError(f"PDF 解析失败：{name}（{exc}）") from exc
    if not result.strip():
        raise AttachmentError(f"PDF 中没有可提取的文本：{name}（扫描件 OCR 暂不支持）")
    return result


def _extract_docx(data: bytes, name: str) -> str:
    try:
        from docx import Document

        document = Document(io.BytesIO(data))
        parts: list[str] = [p.text for p in document.paragraphs if p.text.strip()]
        for table in document.tables:
            for row in table.rows:
                cells = [cell.text.strip() for cell in row.cells]
                if any(cells):
                    parts.append(" | ".join(cells))
        result = "\n".join(parts)
    except Exception as exc:  # noqa: BLE001
        raise AttachmentError(f"DOCX 解析失败：{name}（{exc}）") from exc
    if not result.strip():
        raise AttachmentError(f"DOCX 中没有可提取的文本：{name}")
    return result


def _extract_xlsx(data: bytes, name: str) -> str:
    try:
        from openpyxl import load_workbook

        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        parts: list[str] = []
        try:
            for sheet in workbook.worksheets:
                parts.append(f"## 工作表: {sheet.title}")
                for row in sheet.iter_rows(values_only=True):
                    values = ["" if value is None else str(value) for value in row]
                    if any(value.strip() for value in values):
                        parts.append(" | ".join(values))
                    if sum(len(part) for part in parts) > MAX_EXTRACTED_CHARS * 2:
                        break
        finally:
            workbook.close()
        result = "\n".join(parts)
    except Exception as exc:  # noqa: BLE001
        raise AttachmentError(f"XLSX 解析失败：{name}（{exc}）") from exc
    if not result.strip():
        raise AttachmentError(f"XLSX 中没有可提取的内容：{name}")
    return result


def _extract_pptx(data: bytes, name: str) -> str:
    try:
        from pptx import Presentation

        presentation = Presentation(io.BytesIO(data))
        parts: list[str] = []
        for index, slide in enumerate(presentation.slides, 1):
            slide_parts: list[str] = []
            for shape in slide.shapes:
                if hasattr(shape, "text") and str(shape.text).strip():
                    slide_parts.append(str(shape.text).strip())
            if slide_parts:
                parts.append(f"## 第 {index} 页\n" + "\n".join(slide_parts))
        result = "\n\n".join(parts)
    except Exception as exc:  # noqa: BLE001
        raise AttachmentError(f"PPTX 解析失败：{name}（{exc}）") from exc
    if not result.strip():
        raise AttachmentError(f"PPTX 中没有可提取的文本：{name}")
    return result


def _extract_text(kind: str, data: bytes, name: str) -> str:
    if kind == "text":
        return _decode_text(data, name)
    if kind == "pdf":
        return _extract_pdf(data, name)
    if kind == "docx":
        return _extract_docx(data, name)
    if kind == "xlsx":
        return _extract_xlsx(data, name)
    if kind == "pptx":
        return _extract_pptx(data, name)
    return ""


def _clean_name(name: str | None) -> str:
    value = Path(str(name or "attachment")).name.strip() or "attachment"
    return value[:180]


def _decode_base64(value: str) -> tuple[bytes, str | None]:
    raw = value.strip()
    mime: str | None = None
    if raw.startswith("data:"):
        head, _, data = raw.partition(",")
        if ";base64" not in head:
            raise AttachmentError("附件 data URL 必须使用 base64 编码")
        mime = head[5:].split(";", 1)[0] or None
        raw = data
    try:
        return base64.b64decode(raw, validate=True), mime
    except (binascii.Error, ValueError) as exc:
        raise AttachmentError("附件 base64 数据无效") from exc


def _meta(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "session_id": row["session_id"],
        "name": row["name"],
        "mime": row["mime"],
        "size": int(row["size"]),
        "kind": row["kind"],
        "text_chars": len(row.get("text_content") or ""),
        "created_at": row["created_at"],
    }


def attachment_meta(row: dict[str, Any]) -> dict[str, Any]:
    return _meta(row)


def add_attachment(
    store: Store,
    data_dir: Path,
    *,
    session_id: str,
    path: str | None = None,
    name: str | None = None,
    data_base64: str | None = None,
    mime_type: str | None = None,
) -> dict[str, Any]:
    if store.get_session_meta(session_id) is None:
        raise AttachmentError("Session not found")
    if bool(path) == bool(data_base64):
        raise AttachmentError("Provide exactly one of path or data_base64")
    if path:
        source = Path(path).expanduser()
        if not source.is_file():
            raise AttachmentError(f"附件文件不存在：{path}")
        try:
            data = source.read_bytes()
        except OSError as exc:
            raise AttachmentError(f"无法读取附件：{exc}") from exc
        name = _clean_name(name or source.name)
    else:
        data, embedded_mime = _decode_base64(data_base64 or "")
        mime_type = mime_type or embedded_mime
        name = _clean_name(name or "attachment")
    if len(data) == 0:
        raise AttachmentError("附件为空文件")
    if len(data) > MAX_ATTACHMENT_BYTES:
        raise AttachmentError(
            f"附件过大：{name}（{len(data)} 字节，单文件上限 {MAX_ATTACHMENT_BYTES} 字节）"
        )
    mime = mime_type or mimetypes.guess_type(name)[0] or "application/octet-stream"
    if mime == "application/octet-stream":
        guessed = mimetypes.guess_type(name)[0]
        mime = guessed or mime
    kind = _kind_for(name, mime)
    if kind == "image":
        # Normalize the MIME type to the actual supported image type.
        mime = IMAGE_EXTENSIONS.get(Path(name).suffix.lower(), mime)
    else:
        mime = mime or "text/plain"
    text_content = ""
    if kind != "image":
        text_content = _clip(_extract_text(kind, data, name))
    attachment_id = uuid.uuid4().hex
    suffix = Path(name).suffix.lower()[:16]
    session_dir = data_dir / "attachments" / session_id
    session_dir.mkdir(parents=True, exist_ok=True)
    stored_name = f"{attachment_id}{suffix}"
    (session_dir / stored_name).write_bytes(data)
    stored_path = (Path("attachments") / session_id / stored_name).as_posix()
    now = utcnow()
    with store.connect() as conn:
        conn.execute(
            "INSERT INTO attachments(id, session_id, name, mime, size, kind, text_content, "
            "stored_path, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (
                attachment_id,
                session_id,
                name,
                mime,
                len(data),
                kind,
                text_content,
                stored_path,
                now,
            ),
        )
        row = dict(
            conn.execute("SELECT * FROM attachments WHERE id=?", (attachment_id,)).fetchone()
        )
    return _meta(row)


def get_attachment_row(store: Store, session_id: str, attachment_id: str) -> dict[str, Any]:
    with store.connect() as conn:
        row = conn.execute(
            "SELECT * FROM attachments WHERE id=? AND session_id=?",
            (attachment_id, session_id),
        ).fetchone()
    if row is None:
        raise AttachmentError(f"Attachment not found: {attachment_id}")
    return dict(row)


def get_attachment_rows(
    store: Store, session_id: str, attachment_ids: list[str]
) -> list[dict[str, Any]]:
    if len(attachment_ids) > MAX_ATTACHMENTS_PER_MESSAGE:
        raise AttachmentError(f"每条消息最多 {MAX_ATTACHMENTS_PER_MESSAGE} 个附件")
    unique_ids: list[str] = []
    for attachment_id in attachment_ids:
        if not isinstance(attachment_id, str) or not attachment_id:
            raise AttachmentError("附件 id 无效")
        if attachment_id not in unique_ids:
            unique_ids.append(attachment_id)
    return [get_attachment_row(store, session_id, attachment_id) for attachment_id in unique_ids]


def remove_attachment(store: Store, session_id: str, attachment_id: str) -> bool:
    row = get_attachment_row(store, session_id, attachment_id)
    with store.connect() as conn:
        cur = conn.execute(
            "DELETE FROM attachments WHERE id=? AND session_id=?",
            (attachment_id, session_id),
        )
    stored = store.data_dir / str(row["stored_path"])
    try:
        stored.unlink(missing_ok=True)
    except OSError:
        pass
    return cur.rowcount > 0


def attachment_bytes(data_dir: Path, row: dict[str, Any]) -> bytes:
    path = (data_dir / str(row["stored_path"])).resolve()
    attachments_root = (data_dir / "attachments").resolve()
    if not path.is_relative_to(attachments_root):
        raise AttachmentError("附件存储路径无效")
    try:
        return path.read_bytes()
    except OSError as exc:
        raise AttachmentError(f"附件文件已丢失：{row['name']}") from exc


def build_model_user_content(
    data_dir: Path,
    rows: list[dict[str, Any]],
    text: str,
    *,
    supports_vision: bool = True,
) -> Any:
    """Return a LangChain-compatible user content value for the model."""
    if not rows:
        return text
    blocks: list[dict[str, Any]] = [
        {"type": "text", "text": text.strip() or "请查看我提供的附件。"}
    ]
    total_chars = 0
    for row in rows:
        name = str(row["name"])
        kind = str(row["kind"])
        if kind == "image":
            if not supports_vision:
                raise AttachmentError(
                    "当前模型未启用图片输入能力，无法发送图片附件。请在提供商设置中开启图片输入或移除图片。"
                )
            raw = attachment_bytes(data_dir, row)
            encoded = base64.b64encode(raw).decode("ascii")
            blocks.append({"type": "text", "text": f"[图片附件: {name}]"})
            blocks.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{row['mime']};base64,{encoded}"},
                }
            )
        else:
            content = str(row.get("text_content") or "").strip()
            remaining = max(0, MAX_TOTAL_ATTACHMENT_TEXT - total_chars)
            if len(content) > remaining:
                content = content[:remaining]
            total_chars += len(content)
            blocks.append(
                {
                    "type": "text",
                    "text": f"\n--- 附件: {name} ({kind}) ---\n{content}\n--- 附件结束 ---",
                }
            )
    return blocks
