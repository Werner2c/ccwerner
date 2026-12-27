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
    blocks = build_model_user_content(store.data_dir, rows, "look", supports_vision=True)
    assert blocks[0] == {"type": "text", "text": "look"}
    assert any(block.get("type") == "image_url" for block in blocks)
    image_block = next(block for block in blocks if block.get("type") == "image_url")
    assert image_block["image_url"]["url"].startswith("data:image/png;base64,")
    with pytest.raises(AttachmentError):
        build_model_user_content(store.data_dir, rows, "look", supports_vision=False)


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
    session_dir = store.data_dir / "attachments" / sid
    assert any(session_dir.iterdir())
    assert store.delete_session(sid) is True
    assert not session_dir.exists()
    rows = store.fetchall("SELECT * FROM attachments WHERE session_id=?", (sid,))
    assert rows == []
    assert meta["id"]
