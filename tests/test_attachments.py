from __future__ import annotations

import base64
import io
from pathlib import Path

import pytest

from ccwerner.core import attachments
from ccwerner.core.attachments import AttachmentError, add_attachment, build_model_user_content

PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8/5+hHgAHggJ/PzWvWQAAAABJRU5ErkJggg=="
)


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _docx_bytes() -> bytes:
    from docx import Document

    buffer = io.BytesIO()
    document = Document()
    document.add_paragraph("Hello DOCX attachment")
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "key"
    table.cell(0, 1).text = "value"
    document.save(buffer)
    return buffer.getvalue()


def _xlsx_bytes() -> bytes:
    from openpyxl import Workbook

    buffer = io.BytesIO()
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Data"
    sheet.append(["Name", "Value"])
    sheet.append(["alpha", "1"])
    workbook.save(buffer)
    return buffer.getvalue()


def _pptx_bytes() -> bytes:
    from pptx import Presentation

    buffer = io.BytesIO()
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[5])
    slide.shapes.title.text = "Hello PPTX attachment"
    presentation.save(buffer)
    return buffer.getvalue()


def test_text_image_and_document_extraction(store, workspace: Path) -> None:
    session = store.create_session("Attachments", workspace=str(workspace))
    sid = session["id"]

    text_meta = add_attachment(
        store,
        store.data_dir,
        session_id=sid,
        name="notes.md",
        data_base64=_b64("# 标题\n\n正文".encode()),
    )
    assert text_meta["kind"] == "text"
    assert text_meta["text_chars"] > 0

    image_meta = add_attachment(
        store,
        store.data_dir,
        session_id=sid,
        name="pixel.png",
        data_base64=_b64(PNG_BYTES),
    )
    assert image_meta["kind"] == "image"
    assert image_meta["mime"] == "image/png"

    fixtures = Path(__file__).parent / "assets"
    pdf_meta = add_attachment(
        store,
        store.data_dir,
        session_id=sid,
        name="sample.pdf",
        path=str(fixtures / "sample.pdf"),
    )
    assert pdf_meta["kind"] == "pdf"
    assert pdf_meta["text_chars"] > 0

    docx_meta = add_attachment(
        store, store.data_dir, session_id=sid, name="sample.docx", data_base64=_b64(_docx_bytes())
    )
    xlsx_meta = add_attachment(
        store, store.data_dir, session_id=sid, name="sample.xlsx", data_base64=_b64(_xlsx_bytes())
    )
    pptx_meta = add_attachment(
        store, store.data_dir, session_id=sid, name="sample.pptx", data_base64=_b64(_pptx_bytes())
    )
    assert docx_meta["kind"] == "docx"
    assert xlsx_meta["kind"] == "xlsx"
    assert pptx_meta["kind"] == "pptx"

    rows = attachments.get_attachment_rows(
        store,
        sid,
        [text_meta["id"], pdf_meta["id"], docx_meta["id"], xlsx_meta["id"], pptx_meta["id"]],
    )
    contents = {row["name"]: row["text_content"] for row in rows}
    assert "标题" in contents["notes.md"]
    assert "Hello PDF attachment" in contents["sample.pdf"]
    assert "Hello DOCX attachment" in contents["sample.docx"]
    assert "alpha" in contents["sample.xlsx"]
    assert "Hello PPTX attachment" in contents["sample.pptx"]


def test_model_content_images_and_vision_guard(store, workspace: Path) -> None:
    session = store.create_session("Vision", workspace=str(workspace))
    sid = session["id"]
    image_meta = add_attachment(
        store, store.data_dir, session_id=sid, name="pixel.png", data_base64=_b64(PNG_BYTES)
    )
    text_meta = add_attachment(
        store, store.data_dir, session_id=sid, name="readme.txt", data_base64=_b64(b"hello")
    )
    rows = attachments.get_attachment_rows(store, sid, [text_meta["id"], image_meta["id"]])
    durable = build_model_user_content(
        store.data_dir, rows, "look", supports_vision=True, workspace=workspace
    )
    assert isinstance(durable, str)
    assert durable.startswith("look")
    assert f"attachment_id={image_meta['id']}" in durable
    assert "dimensions=1x1" in durable
    assert "path=.ccwerner/attachments/" in durable
    assert "data:image" not in durable and "base64," not in durable
    assert "hello" not in durable
    assert text_meta["mirror_path"].endswith("readme.txt")
    # Image bytes exist only in the request-time projection.
    blocks = attachments.materialize_model_content(
        durable,
        data_dir=store.data_dir,
        session_id=sid,
        store=store,
        supports_vision=True,
    )
    assert isinstance(blocks, list)
    assert any(block.get("type") == "text" and "look" in block["text"] for block in blocks)
    assert any(block.get("type") == "image_url" for block in blocks)
    assert all("ccwerner-image-ref" not in str(block) for block in blocks)
    image_block = next(block for block in blocks if block.get("type") == "image_url")
    assert image_block["image_url"]["url"].startswith("data:image/png;base64,")
    no_vision = build_model_user_content(
        store.data_dir, rows, "look", supports_vision=False, workspace=workspace
    )
    projected = attachments.materialize_model_content(
        no_vision,
        data_dir=store.data_dir,
        session_id=sid,
        store=store,
        supports_vision=False,
    )
    assert "当前模型未启用图片输入" in str(projected)
    assert "image_url" not in str(projected)


def test_rejection_limits_and_session_cleanup(store, workspace: Path) -> None:
    session = store.create_session("Limits", workspace=str(workspace))
    sid = session["id"]
    with pytest.raises(AttachmentError):
        add_attachment(
            store, store.data_dir, session_id=sid, name="bad.exe", data_base64=_b64(b"MZ")
        )
    with pytest.raises(AttachmentError):
        add_attachment(
            store, store.data_dir, session_id=sid, name="empty.txt", data_base64=_b64(b"")
        )
    with pytest.raises(AttachmentError):
        add_attachment(store, store.data_dir, session_id="missing", name="a.txt", data_base64=_b64(b"x"))
    with pytest.raises(AttachmentError):
        add_attachment(
            store,
            store.data_dir,
            session_id=sid,
            name="big.txt",
            data_base64=_b64(b"x" * (attachments.MAX_ATTACHMENT_BYTES + 1)),
        )

    meta = add_attachment(
        store, store.data_dir, session_id=sid, name="keep.txt", data_base64=_b64(b"keep")
    )
    object_files = list((store.data_dir / "attachments" / "v1" / "objects").glob("*/*"))
    assert len(object_files) == 1
    assert object_files[0].is_file()
    attachments.materialize_workspace_attachment(workspace, store.data_dir, attachments.get_attachment_row(store, sid, meta["id"]))
    mirror = workspace / meta["mirror_path"]
    assert mirror.is_file()
    assert store.delete_session(sid) is True
    assert not mirror.exists()
    assert not any((store.data_dir / "attachments" / "v1" / "objects").glob("*/*"))
    rows = store.fetchall("SELECT * FROM attachments WHERE session_id=?", (sid,))
    assert rows == []
    assert meta["id"]


def test_content_addressed_dedupe_and_reference_cleanup(store, workspace: Path) -> None:
    first = store.create_session("first", workspace=str(workspace))
    second = store.create_session("second", workspace=str(workspace))
    a = add_attachment(
        store, store.data_dir, session_id=first["id"], name="a.png", data_base64=_b64(PNG_BYTES)
    )
    b = add_attachment(
        store, store.data_dir, session_id=second["id"], name="b.png", data_base64=_b64(PNG_BYTES)
    )
    rows = [attachments.get_attachment_row(store, r["session_id"], r["id"]) for r in (a, b)]
    assert rows[0]["stored_path"] == rows[1]["stored_path"]
    assert len(list((store.data_dir / "attachments" / "v1" / "objects").glob("*/*"))) == 1
    attachments.materialize_workspace_attachment(workspace, store.data_dir, rows[0])
    attachments.materialize_workspace_attachment(workspace, store.data_dir, rows[1])
    assert store.delete_session(first["id"]) is True
    assert len(list((store.data_dir / "attachments" / "v1" / "objects").glob("*/*"))) == 1
    assert not (workspace / a["mirror_path"]).exists()
    assert (workspace / b["mirror_path"]).is_file()
    assert store.delete_session(second["id"]) is True
    assert not any((store.data_dir / "attachments" / "v1" / "objects").glob("*/*"))
    assert not (workspace / b["mirror_path"]).exists()


async def test_image_validation_normalization_and_spoof_rejection(store, workspace: Path) -> None:
    from PIL import Image

    session = store.create_session("normalize", workspace=str(workspace))
    sid = session["id"]
    with pytest.raises(AttachmentError, match="图片校验失败"):
        add_attachment(
            store,
            store.data_dir,
            session_id=sid,
            name="spoof.png",
            data_base64=_b64(b"not really an image"),
        )

    source = io.BytesIO()
    # Larger than the long-edge budget and taller than the 4M pixel budget.
    Image.new("RGB", (3000, 1600), (24, 120, 240)).save(source, format="PNG")
    meta = add_attachment(
        store,
        store.data_dir,
        session_id=sid,
        name="large scan.png",
        data_base64=_b64(source.getvalue()),
    )
    assert meta["width"] <= 2048 and meta["height"] <= 2048
    assert meta["width"] * meta["height"] <= attachments.MAX_IMAGE_PIXELS
    assert meta["size"] <= attachments.MAX_IMAGE_BYTES
    assert meta["original_size"] == len(source.getvalue())
    assert len(meta["sha256"]) == 64
    attachments.materialize_workspace_attachment(
        workspace, store.data_dir, attachments.get_attachment_row(store, sid, meta["id"])
    )
    mirror = workspace / meta["mirror_path"]
    assert mirror.name == "large scan.png"
    with Image.open(mirror) as normalized:
        assert normalized.format == "PNG"
        assert normalized.mode == "RGB"
        assert normalized.size == (meta["width"], meta["height"])
    # Reserved attachment mirrors cannot be edited with built-in file tools.
    from ccwerner.core.tools import _edit_file, _write_file

    class Ctx:
        pass

    ctx = Ctx()
    ctx.workspace = workspace
    ctx.permission_mode = "workspace_write"
    ctx.allow_outside_workspace = False
    with pytest.raises(PermissionError, match="read-only"):
        await _write_file(ctx, meta["mirror_path"], "overwrite")
    with pytest.raises(PermissionError, match="read-only"):
        await _edit_file(ctx, meta["mirror_path"], "large", "small")
