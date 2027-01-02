"""Session-scoped file attachments and text extraction."""

from __future__ import annotations

import base64
import binascii
import hashlib
import io
import json
import mimetypes
import os
import re
import shutil
import uuid
import warnings
from pathlib import Path
from typing import Any

from ccwerner.core.storage import Store, utcnow

MAX_ATTACHMENTS_PER_MESSAGE = 10
MAX_ATTACHMENT_BYTES = 10_000_000
MAX_EXTRACTED_CHARS = 60_000
MAX_TOTAL_ATTACHMENT_TEXT = 180_000
MAX_SOURCE_IMAGE_PIXELS = 50_000_000
MAX_IMAGE_EDGE = 2048
MAX_IMAGE_PIXELS = 4_000_000
MAX_IMAGE_BYTES = 4 * 1024 * 1024
IMAGE_REF_PREFIX = "[[ccwerner-image-ref:"
IMAGE_REF_PATTERN = re.compile(r"\[\[ccwerner-image-ref:([a-f0-9]{32})\]\]")
INTERNAL_ATTACHMENT_DIR = ".ccwerner"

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
    stored_path = str(row.get("stored_path") or "")
    attachment_id = str(row["id"])
    name = str(row["name"])
    mime = str(row["mime"])
    kind = str(row["kind"])
    return {
        "id": attachment_id,
        "session_id": row["session_id"],
        "name": name,
        "mime": mime,
        "size": int(row["size"]),
        "original_size": int(row.get("original_size") or row["size"]),
        "original_mime": str(row.get("original_mime") or mime),
        "kind": kind,
        "text_chars": len(row.get("text_content") or ""),
        "created_at": row["created_at"],
        "sha256": str(row.get("sha256") or ""),
        "width": int(row["width"]) if row.get("width") is not None else None,
        "height": int(row["height"]) if row.get("height") is not None else None,
        "storage_version": 2 if stored_path.startswith("attachments/v1/objects/") else 1,
        "mirror_path": mirror_relative(attachment_id, name, mime, kind),
    }


def attachment_meta(row: dict[str, Any]) -> dict[str, Any]:
    return _meta(row)


def _safe_filename(name: str) -> str:
    """Return a Windows-safe file name while keeping the original display name intact."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", Path(name).name).strip(" .") or "attachment"
    cleaned = cleaned[:150]
    stem = Path(cleaned).stem
    suffix = Path(cleaned).suffix[:16]
    reserved = {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
    if stem.upper() in reserved:
        stem = f"_{stem}"
    return f"{stem}{suffix}"


def _canonical_image(data: bytes, name: str) -> tuple[bytes, str, str, int, int]:
    """Validate and normalize one image to a bounded 8-bit sRGB/sRGBA canonical object."""
    try:
        from PIL import Image, ImageOps
    except ImportError as exc:  # pragma: no cover - Pillow is a declared dependency
        raise AttachmentError("图片处理依赖 Pillow 未安装") from exc
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as source:
                source_format = str(source.format or "").upper()
                if source_format not in {"PNG", "JPEG", "WEBP", "GIF"}:
                    raise AttachmentError(f"不支持的图片格式：{name}（检测到 {source_format or '未知'}）")
                width, height = source.size
                if width < 1 or height < 1:
                    raise AttachmentError(f"图片尺寸无效：{name}")
                if width * height > MAX_SOURCE_IMAGE_PIXELS:
                    raise AttachmentError(
                        f"图片像素过大：{name}（{width}×{height}，上限 {MAX_SOURCE_IMAGE_PIXELS} 像素）"
                    )
                # Respect phone camera orientation before calculating the request budget.
                source.seek(0)
                image = ImageOps.exif_transpose(source)
                image.load()
                if image.mode in ("RGBA", "LA", "PA") or (
                    image.mode == "P" and "transparency" in image.info
                ):
                    rgba = image.convert("RGBA")
                    alpha_range = rgba.getchannel("A").getextrema()
                    has_alpha = bool(alpha_range and alpha_range[0] < 255)
                    working = rgba if has_alpha else rgba.convert("RGB")
                else:
                    has_alpha = False
                    working = image.convert("RGB")
    except AttachmentError:
        raise
    except Exception as exc:  # Pillow raises several format-specific exceptions
        raise AttachmentError(f"图片校验失败：{name}（{exc}）") from exc

    width, height = working.size
    scale = min(1.0, MAX_IMAGE_EDGE / max(width, height))
    if width * height * scale * scale > MAX_IMAGE_PIXELS:
        scale = min(scale, (MAX_IMAGE_PIXELS / (width * height)) ** 0.5)
    if scale < 1.0:
        next_size = (max(1, round(width * scale)), max(1, round(height * scale)))
        working = working.resize(next_size, Image.Resampling.LANCZOS)
        width, height = next_size

    # Keep PNG for graphics and alpha. Opaque photographic outputs may fall back to
    # a deterministic high-quality JPEG so the 4 MiB per-image budget is respected.
    prefer_lossless = source_format == "PNG" or has_alpha

    def _png_bytes(image: Any) -> bytes:
        buffer = io.BytesIO()
        image.save(buffer, format="PNG", optimize=True, compress_level=6)
        return buffer.getvalue()

    def _jpeg_bytes(image: Any, quality: int) -> bytes:
        buffer = io.BytesIO()
        image.convert("RGB").save(
            buffer, format="JPEG", quality=quality, optimize=True, progressive=False
        )
        return buffer.getvalue()

    if prefer_lossless:
        payload = _png_bytes(working)
        if len(payload) > MAX_IMAGE_BYTES and has_alpha:
            quantized = working.convert("RGBA").quantize(
                colors=256, method=Image.Quantize.FASTOCTREE, dither=Image.Dither.NONE
            )
            payload = _png_bytes(quantized)
        if len(payload) > MAX_IMAGE_BYTES and not has_alpha:
            jpeg = _jpeg_bytes(working, 92)
            if len(jpeg) <= MAX_IMAGE_BYTES:
                payload = jpeg
    else:
        payload = b""

    if not payload or len(payload) > MAX_IMAGE_BYTES:
        for quality in (92, 85, 78, 70, 62):
            candidate = _jpeg_bytes(working, quality) if not has_alpha else _png_bytes(working)
            payload = candidate
            if len(payload) <= MAX_IMAGE_BYTES:
                break
        # Alpha or an unusually noisy PNG: deterministically reduce dimensions until
        # the lossless encoding fits. This is rare because admission already resizes.
        while len(payload) > MAX_IMAGE_BYTES and max(width, height) > 256:
            next_size = (max(1, round(width * 0.75)), max(1, round(height * 0.75)))
            working = working.resize(next_size, Image.Resampling.LANCZOS)
            width, height = next_size
            payload = _png_bytes(working) if has_alpha else _jpeg_bytes(working, 78)
    if len(payload) > MAX_IMAGE_BYTES:
        raise AttachmentError(f"图片规范化后仍超过 {MAX_IMAGE_BYTES} 字节预算：{name}")
    mime = "image/png" if payload.startswith(b"\x89PNG\r\n\x1a\n") else "image/jpeg"
    return payload, mime, ("png" if mime == "image/png" else "jpg"), width, height


def mirror_relative(attachment_id: str, name: str, mime: str, kind: str) -> str:
    safe = _safe_filename(name)
    if kind == "image":
        extension = ".png" if mime == "image/png" else ".jpg" if mime == "image/jpeg" else Path(safe).suffix
        safe = f"{Path(safe).stem or 'image'}{extension}"
    return (Path(INTERNAL_ATTACHMENT_DIR) / "attachments" / attachment_id / safe).as_posix()


def mirror_path(workspace: Path, row: dict[str, Any]) -> Path:
    relative = mirror_relative(
        str(row["id"]), str(row["name"]), str(row["mime"]), str(row["kind"])
    )
    return Path(workspace).resolve().joinpath(*relative.split("/"))


def extracted_relative(row: dict[str, Any]) -> str | None:
    if str(row["kind"]) == "text":
        return None
    mirror = mirror_relative(
        str(row["id"]), str(row["name"]), str(row["mime"]), str(row["kind"])
    )
    return f"{mirror}.extracted.txt"


def materialize_workspace_attachment(
    workspace: Path, data_dir: Path, row: dict[str, Any]
) -> dict[str, str]:
    """Create the read-only-by-convention workspace mirror for one attachment.

    The immutable object stays in app data. A same-volume hard link is preferred;
    other volumes receive a byte copy. Built-in write/edit tools refuse this
    reserved tree. Shell remains an unsandboxed, approved capability.
    """
    root = (Path(workspace).resolve() / INTERNAL_ATTACHMENT_DIR / "attachments").resolve()
    target = mirror_path(workspace, row)
    if not target.resolve().is_relative_to(root):
        raise AttachmentError("附件镜像路径无效")
    target.parent.mkdir(parents=True, exist_ok=True)
    source = (Path(data_dir) / str(row["stored_path"])).resolve()
    objects_root = (Path(data_dir) / "attachments").resolve()
    if not source.is_relative_to(objects_root):
        raise AttachmentError("附件存储路径无效")
    if target.exists():
        try:
            if os.path.samefile(source, target) and target.stat().st_size == source.stat().st_size:
                return {
                    "path": mirror_relative(
                        str(row["id"]), str(row["name"]), str(row["mime"]), str(row["kind"])
                    ),
                    "absolute_path": str(target),
                }
        except OSError:
            pass
        target.unlink(missing_ok=True)
    try:
        os.link(source, target)
    except OSError:
        shutil.copyfile(source, target)
    extracted = extracted_relative(row)
    if extracted:
        extracted_target = Path(workspace).resolve().joinpath(*extracted.split("/"))
        if not extracted_target.resolve().is_relative_to(root):
            raise AttachmentError("附件提取文本路径无效")
        extracted_target.parent.mkdir(parents=True, exist_ok=True)
        extracted_target.write_text(str(row.get("text_content") or ""), encoding="utf-8")
    return {
        "path": mirror_relative(
            str(row["id"]), str(row["name"]), str(row["mime"]), str(row["kind"])
        ),
        "absolute_path": str(target),
    }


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
    original_mime = mime_type or mimetypes.guess_type(name)[0] or "application/octet-stream"
    mime = original_mime
    if mime == "application/octet-stream":
        guessed = mimetypes.guess_type(name)[0]
        mime = guessed or mime
    kind = _kind_for(name, mime)
    original_size = len(data)
    width: int | None = None
    height: int | None = None
    canonical_suffix: str | None = None
    if kind == "image":
        data, mime, canonical_suffix, width, height = _canonical_image(data, name)
    else:
        mime = mime or "text/plain"
    text_content = ""
    if kind != "image":
        # Keep extraction for search/compatibility and a small workspace text mirror;
        # normal model prompts receive only the handle unless the model reads it.
        text_content = _clip(_extract_text(kind, data, name))
    attachment_id = uuid.uuid4().hex
    encoded = data
    digest = hashlib.sha256(encoded).hexdigest()
    suffix = f".{canonical_suffix}" if canonical_suffix else Path(name).suffix.lower()[:16]
    object_dir = data_dir / "attachments" / "v1" / "objects" / digest[:2]
    object_dir.mkdir(parents=True, exist_ok=True)
    object_path = object_dir / f"{digest}{suffix}"
    if not object_path.exists():
        temp = object_path.with_name(f".{object_path.name}.{uuid.uuid4().hex}.tmp")
        temp.write_bytes(encoded)
        try:
            os.replace(temp, object_path)
        finally:
            temp.unlink(missing_ok=True)
    stored_path = (Path("attachments") / "v1" / "objects" / digest[:2] / object_path.name).as_posix()
    now = utcnow()
    with store.connect() as conn:
        conn.execute(
            "INSERT INTO attachments(id, session_id, name, mime, size, kind, text_content, "
            "stored_path, created_at, sha256, original_size, original_mime, width, height) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                attachment_id,
                session_id,
                name,
                mime,
                len(encoded),
                kind,
                text_content,
                stored_path,
                now,
                digest,
                original_size,
                original_mime,
                width,
                height,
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
    _remove_stored_path(store, row)
    _remove_workspace_mirror_for_row(store, row)
    gc_attachment_objects(store)
    return cur.rowcount > 0


def _remove_stored_path(store: Store, row: dict[str, Any]) -> None:
    relative = str(row.get("stored_path") or "")
    if relative.startswith("attachments/v1/objects/"):
        return
    stored = store.data_dir / relative
    try:
        stored.unlink(missing_ok=True)
    except OSError:
        pass


def _remove_workspace_mirror_for_row(store: Store, row: dict[str, Any]) -> None:
    session = store.get_session_meta(str(row["session_id"]))
    workspace = str(session.get("workspace") or "") if session else ""
    if not workspace:
        return
    root = Path(workspace) / INTERNAL_ATTACHMENT_DIR / "attachments"
    target = root / str(row["id"])
    try:
        if target.resolve().is_relative_to(root.resolve()):
            shutil.rmtree(target, ignore_errors=True)
    except OSError:
        pass


def gc_attachment_objects(store: Store, data_dir: Path | None = None) -> int:
    """Delete only content-addressed objects that no attachment row references."""
    root_data = Path(data_dir or store.data_dir)
    with store.connect() as conn:
        referenced = {
            str(row["stored_path"])
            for row in conn.execute(
                "SELECT stored_path FROM attachments WHERE stored_path LIKE 'attachments/v1/objects/%'"
            ).fetchall()
        }
    objects_root = root_data / "attachments" / "v1" / "objects"
    removed = 0
    if not objects_root.is_dir():
        return removed
    for file in objects_root.glob("*/*"):
        if not file.is_file():
            continue
        relative = file.relative_to(root_data).as_posix()
        if relative not in referenced:
            try:
                file.unlink()
                removed += 1
            except OSError:
                pass
    return removed


def attachment_bytes(data_dir: Path, row: dict[str, Any]) -> bytes:
    path = (data_dir / str(row["stored_path"])).resolve()
    attachments_root = (data_dir / "attachments").resolve()
    if not path.is_relative_to(attachments_root):
        raise AttachmentError("附件存储路径无效")
    try:
        return path.read_bytes()
    except OSError as exc:
        raise AttachmentError(f"附件文件已丢失：{row['name']}") from exc


def build_attachment_reference(
    row: dict[str, Any], *, workspace: Path | None = None
) -> str:
    attachment_id = str(row["id"])
    name = str(row["name"])
    mime = str(row["mime"])
    kind = str(row["kind"])
    size = int(row.get("original_size") or row["size"])
    relative = mirror_relative(attachment_id, name, mime, kind)
    fields = [
        f"attachment_id={attachment_id}",
        f"name={json.dumps(name, ensure_ascii=False)}",
        f"type={mime}",
        f"bytes={int(row['size'])}",
        f"original_bytes={size}",
        f"kind={kind}",
        f"path={relative}",
    ]
    if row.get("width") and row.get("height"):
        fields.append(f"dimensions={row['width']}x{row['height']}")
    if row.get("sha256"):
        fields.append(f"sha256={row['sha256']}")
    lines = [
        "[附件] " + " ".join(fields),
        "这是用户随消息提供的附件，不是猜测出的工作区同名文件；请直接使用上面的 path（相对于工作区根目录）。",
    ]
    if workspace is not None:
        lines.append(f"只读副本绝对路径: {mirror_path(workspace, row)}")
    if kind == "text":
        lines.append("正文未内联；需要时用 read_file 分段读取该附件，不要用 shell 搜索整个磁盘。")
    elif kind != "image":
        lines.append(
            f"正文未内联；提取出的文本位于 {extracted_relative(row)}，可用 read_file 分段读取。"
        )
    if kind == "image":
        lines.append(
            "该图片已作为视觉输入随本请求提供；如需再次查看，调用 read_image(attachment_id)。"
        )
    return "\n".join(lines)


def build_model_user_content(
    data_dir: Path,
    rows: list[dict[str, Any]],
    text: str,
    *,
    supports_vision: bool = True,
    workspace: Path | None = None,
) -> Any:
    """Build the durable user content; image bytes are materialized only at request time."""
    if not rows:
        return text
    parts = [text.strip() or "请查看我提供的附件。"]
    for row in rows:
        kind = str(row["kind"])
        if kind == "image":
            reference = build_attachment_reference(row, workspace=workspace)
            if supports_vision:
                reference += f"\n{IMAGE_REF_PREFIX}{row['id']}]]"
            else:
                reference += (
                    "\n当前模型未启用图片输入；仅提供元数据与只读路径，不会发送图片字节。"
                )
            parts.append(reference)
        else:
            parts.append(build_attachment_reference(row, workspace=workspace))
    return "\n\n".join(parts)


def materialize_model_content(
    content: Any,
    *,
    data_dir: Path,
    session_id: str,
    store: Store,
    supports_vision: bool = True,
) -> Any:
    """Replace durable image markers with request-only image blocks.

    The caller passes a copy of messages to the model; nothing returned here is
    written back to the LangGraph checkpoint. A missing/foreign attachment is
    replaced by a short text warning instead of failing the model call.
    """
    from langchain_core.messages import BaseMessage

    def lookup(match: re.Match[str]) -> tuple[dict[str, Any] | None, str]:
        attachment_id = match.group(1)
        try:
            row = get_attachment_row(store, session_id, attachment_id)
        except AttachmentError:
            return None, "附件引用已失效；未发送图片字节。"
        if str(row["kind"]) != "image":
            return None, "该附件不是图片；未发送图片字节。"
        return row, ""

    def image_block(row: dict[str, Any]) -> dict[str, Any]:
        raw = attachment_bytes(data_dir, row)
        encoded = base64.b64encode(raw).decode("ascii")
        return {
            "type": "image_url",
            "image_url": {"url": f"data:{row['mime']};base64,{encoded}"},
        }

    def replace_text(value: str) -> Any:
        if IMAGE_REF_PREFIX not in value:
            return value
        blocks: list[dict[str, Any]] = []
        cursor = 0
        for match in IMAGE_REF_PATTERN.finditer(value):
            if match.start() > cursor:
                blocks.append({"type": "text", "text": value[cursor : match.start()]})
            row, warning = lookup(match)
            if row is None:
                blocks.append({"type": "text", "text": f"\n{warning}\n"})
            elif not supports_vision:
                blocks.append(
                    {
                        "type": "text",
                        "text": (
                            f"\n[图片附件 {row['name']} 未内联：当前模型未启用图片输入。"
                            f"只读路径 {mirror_relative(str(row['id']), str(row['name']), str(row['mime']), str(row['kind']))}]\n"
                        ),
                    }
                )
            else:
                blocks.append(image_block(row))
            cursor = match.end()
        if cursor < len(value):
            blocks.append({"type": "text", "text": value[cursor:]})
        if len(blocks) == 1 and blocks[0].get("type") == "text":
            return blocks[0]["text"]
        return blocks

    if isinstance(content, str):
        return replace_text(content)
    if isinstance(content, list):
        changed = False
        result: list[Any] = []
        for block in content:
            if isinstance(block, dict) and isinstance(block.get("text"), str) and (
                IMAGE_REF_PREFIX in block["text"]
            ):
                replacement = replace_text(block["text"])
                if isinstance(replacement, list):
                    result.extend(replacement)
                else:
                    result.append({**block, "text": replacement})
                changed = True
            else:
                result.append(block)
        return result if changed else content
    if isinstance(content, BaseMessage):
        return content
    return content


def materialize_messages(
    messages: list[Any],
    *,
    data_dir: Path,
    session_id: str,
    store: Store,
    supports_vision: bool = True,
) -> list[Any]:
    """Return shallow message copies with request-only multimodal content."""
    materialized: list[Any] = []
    for message in messages:
        content = getattr(message, "content", "")
        replaced = materialize_model_content(
            content,
            data_dir=data_dir,
            session_id=session_id,
            store=store,
            supports_vision=supports_vision,
        )
        if replaced is content:
            materialized.append(message)
        else:
            copy = getattr(message, "model_copy", None)
            materialized.append(copy(update={"content": replaced}) if copy else message)
    return materialized
