"""Tests for the attachments feature (spec/09-attachments.md).

Covers: storage CRUD, sidecar markdown round-trip, PDF text-layer
extraction, async worker (extract + summarize), summarizer tier picking
and prompt structure, the post-append `## Attachments` helper, and the
API surface (upload/list/get/raw/delete).

The Svelte UI lands in a later batch; tests stop at the API.
"""

from __future__ import annotations

import asyncio
import io
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from meeting_minutes.api.deps import get_config, get_db_session
from meeting_minutes.api.routes.attachments import router
from meeting_minutes.attachments import (
    pipeline_integration as pi_mod,
)
from meeting_minutes.attachments import sidecar as sidecar_mod
from meeting_minutes.attachments import storage as storage_mod
from meeting_minutes.attachments import summarizer as summarizer_mod
from meeting_minutes.attachments import worker as worker_mod
from meeting_minutes.attachments.extractors import (
    ExtractionError,
    extract,
    extract_docx,
    extract_image,
    extract_link,
    extract_pdf,
    extract_pptx,
)
from meeting_minutes.attachments.storage import DuplicateAttachment
from meeting_minutes.attachments.summarizer import (
    SummaryRequest,
    SummaryTier,
    build_summary_prompt,
    pick_tier,
    promote_bold_leads_to_headers,
    summarize_attachment,
)
from meeting_minutes.config import AppConfig
from meeting_minutes.models import LLMResponse
from meeting_minutes.system3.db import (
    AttachmentORM,
    MeetingORM,
    create_tables,
)


# ---------------------------------------------------------------------------
# Shared fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def session_factory():
    """In-memory SQLite that survives across threads (TestClient uses one)."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _load_vec_on_connect(dbapi_conn, connection_record):
        try:
            import sqlite_vec

            dbapi_conn.enable_load_extension(True)
            sqlite_vec.load(dbapi_conn)
        except Exception:
            pass

    create_tables(engine)
    return sessionmaker(bind=engine, autoflush=False, autocommit=False)


@pytest.fixture
def session(session_factory):
    s = session_factory()
    yield s
    s.close()


@pytest.fixture
def data_dir(tmp_path) -> Path:
    return tmp_path / "data"


@pytest.fixture
def meeting_id(session) -> str:
    """Insert a stub meeting so the FK is satisfiable."""
    mid = f"m-{uuid.uuid4().hex[:8]}"
    now = datetime.now(timezone.utc)
    session.add(
        MeetingORM(
            meeting_id=mid,
            title="Test meeting",
            date=now,
            meeting_type="standup",
            status="final",
            duration="15 minutes",
            created_at=now,
            updated_at=now,
        )
    )
    session.commit()
    return mid


def _minimal_pdf_bytes(text: str = "Hello attachment world") -> bytes:
    """Build a tiny single-page PDF using pypdf so tests don't ship a binary fixture.

    Embeds ``text`` on a single page; text-layer extraction returns it verbatim
    (modulo whitespace).
    """
    from pypdf import PdfWriter
    from pypdf.generic import (
        ArrayObject,
        DecodedStreamObject,
        DictionaryObject,
        FloatObject,
        NameObject,
        NumberObject,
    )

    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    # Build a simple content stream that uses the standard /Helvetica font.
    # Coordinates put the text near the top of the page.
    safe = text.replace("(", r"\(").replace(")", r"\)")
    content = (
        f"BT /F1 24 Tf 72 720 Td ({safe}) Tj ET".encode("latin-1")
    )
    stream = DecodedStreamObject()
    stream.set_data(content)
    page[NameObject("/Contents")] = stream

    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    resources = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
    )
    page[NameObject("/Resources")] = resources
    page[NameObject("/MediaBox")] = ArrayObject(
        [NumberObject(0), NumberObject(0), FloatObject(612), FloatObject(792)]
    )

    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Sidecar
# ---------------------------------------------------------------------------


def test_sidecar_round_trip(tmp_path):
    """Write then parse — every field survives, including empty summary."""
    path = tmp_path / "abc.md"
    sidecar_mod.write_attachment_sidecar(
        path,
        frontmatter={
            "attachment_id": "abc",
            "meeting_id": "m1",
            "kind": "file",
            "title": "Q3 forecast",
            "summary_status": "pending",
        },
        extracted="--- Page 1 ---\nLine one\nLine two",
        summary="",
    )
    parsed = sidecar_mod.parse_attachment_sidecar(path)
    assert parsed.frontmatter["attachment_id"] == "abc"
    assert parsed.frontmatter["title"] == "Q3 forecast"
    assert parsed.frontmatter["summary_status"] == "pending"
    assert "Line one" in parsed.extracted
    assert parsed.summary == ""


def test_sidecar_update_summary(tmp_path):
    """update_summary preserves extracted text and sets the status fields."""
    path = tmp_path / "abc.md"
    sidecar_mod.write_attachment_sidecar(
        path,
        frontmatter={
            "attachment_id": "abc",
            "meeting_id": "m1",
            "summary_status": "pending",
        },
        extracted="EXTRACTED BODY",
        summary="",
    )

    sidecar_mod.update_summary(
        path,
        summary="Two-sentence summary.\nSecond line.",
        summary_status="ready",
        summary_target="short",
    )

    parsed = sidecar_mod.parse_attachment_sidecar(path)
    assert parsed.summary.startswith("Two-sentence summary.")
    assert parsed.extracted == "EXTRACTED BODY"
    assert parsed.frontmatter["summary_status"] == "ready"
    assert parsed.frontmatter["summary_target"] == "short"


def test_sidecar_missing_file_returns_empty(tmp_path):
    parsed = sidecar_mod.parse_attachment_sidecar(tmp_path / "does_not_exist.md")
    assert parsed.frontmatter == {}
    assert parsed.summary == ""
    assert parsed.extracted == ""


# ---------------------------------------------------------------------------
# PDF extractor
# ---------------------------------------------------------------------------


def test_extract_pdf_text_layer(tmp_path):
    pdf_bytes = _minimal_pdf_bytes("Hello attachment world")
    path = tmp_path / "tiny.pdf"
    path.write_bytes(pdf_bytes)

    text, method = extract_pdf(path)
    assert method == "pdf-text-layer"
    assert "Hello attachment world" in text
    assert "--- Page 1 ---" in text


def test_extract_dispatches_by_mime(tmp_path):
    path = tmp_path / "tiny.pdf"
    path.write_bytes(_minimal_pdf_bytes())
    text, method = extract(path, "application/pdf")
    assert method == "pdf-text-layer"
    assert text  # non-empty


def test_extract_unknown_mime_raises(tmp_path):
    path = tmp_path / "weird.xyz"
    path.write_bytes(b"whatever")
    with pytest.raises(ExtractionError):
        extract(path, "application/x-unknown")


# ---------------------------------------------------------------------------
# DOCX extractor
# ---------------------------------------------------------------------------


def _build_docx(path: Path, *, paragraphs: list[str], table_rows: list[list[str]] | None = None) -> None:
    """Helper: write a real DOCX with the given paragraphs + an optional table."""
    from docx import Document  # type: ignore

    doc = Document()
    for p in paragraphs:
        doc.add_paragraph(p)
    if table_rows:
        table = doc.add_table(rows=len(table_rows), cols=len(table_rows[0]))
        for ri, row in enumerate(table_rows):
            for ci, cell_text in enumerate(row):
                table.rows[ri].cells[ci].text = cell_text
    doc.save(str(path))


def test_extract_docx_returns_paragraphs_in_order(tmp_path):
    path = tmp_path / "doc.docx"
    _build_docx(path, paragraphs=["First paragraph.", "Second paragraph."])

    text, method = extract_docx(path)
    assert method == "docx"
    assert text.index("First paragraph.") < text.index("Second paragraph.")


def test_extract_docx_renders_table_as_markdown(tmp_path):
    path = tmp_path / "with_table.docx"
    _build_docx(
        path,
        paragraphs=["Lead paragraph."],
        table_rows=[
            ["Name", "Owner"],
            ["Migration", "Alice"],
            ["Rollout", "Bob"],
        ],
    )

    text, method = extract_docx(path)
    assert method == "docx"
    # Table renders as `| col | col |`-style rows; verify content survived.
    assert "| Name | Owner |" in text
    assert "| Migration | Alice |" in text
    assert "| Rollout | Bob |" in text


def test_extract_docx_dispatch(tmp_path):
    path = tmp_path / "via_dispatch.docx"
    _build_docx(path, paragraphs=["dispatched"])
    text, method = extract(
        path,
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    assert "dispatched" in text
    assert method == "docx"


# ---------------------------------------------------------------------------
# PPTX extractor
# ---------------------------------------------------------------------------


def _build_pptx(
    path: Path,
    *,
    slides: list[tuple[str, list[str], str | None]],  # (title, body_lines, notes)
) -> None:
    """Helper: build a real PPTX with title-only slides plus notes."""
    from pptx import Presentation  # type: ignore

    prs = Presentation()
    blank_layout = prs.slide_layouts[5]  # title-only layout
    for title, body_lines, notes in slides:
        slide = prs.slides.add_slide(blank_layout)
        if title and slide.shapes.title is not None:
            slide.shapes.title.text = title
        if body_lines:
            # Add a separate text box for body content.
            from pptx.util import Inches  # type: ignore

            tx = slide.shapes.add_textbox(
                Inches(1), Inches(2), Inches(8), Inches(4)
            ).text_frame
            tx.text = body_lines[0]
            for extra in body_lines[1:]:
                tx.add_paragraph().text = extra
        if notes:
            slide.notes_slide.notes_text_frame.text = notes
    prs.save(str(path))


def test_extract_pptx_includes_titles_bodies_and_notes(tmp_path):
    path = tmp_path / "deck.pptx"
    _build_pptx(
        path,
        slides=[
            ("Q3 forecast", ["ARR landed at $12.7M", "EMEA mid-market drove growth"], "Talk about EMEA wins"),
            ("Risks", ["Renewals slipping in APAC"], None),
        ],
    )

    text, method = extract_pptx(path)
    assert method == "pptx"
    # Slide markers + titles
    assert "--- Slide 1: Q3 forecast ---" in text
    assert "--- Slide 2: Risks ---" in text
    # Body content survives
    assert "$12.7M" in text
    assert "EMEA mid-market drove growth" in text
    assert "Renewals slipping in APAC" in text
    # Speaker notes carry through with a label so the LLM knows what they are
    assert "Speaker notes:" in text
    assert "Talk about EMEA wins" in text


def test_extract_pptx_blank_slide_renders_placeholder(tmp_path):
    path = tmp_path / "thin.pptx"
    _build_pptx(path, slides=[("Title only", [], None)])

    text, _ = extract_pptx(path)
    assert "--- Slide 1: Title only ---" in text
    assert "no text content" in text


# ---------------------------------------------------------------------------
# Image OCR
# ---------------------------------------------------------------------------


def _build_image(path: Path, color=(255, 255, 255), size=(100, 50)) -> None:
    """Helper: write a tiny PNG so we have an image file on disk."""
    from PIL import Image  # type: ignore

    Image.new("RGB", size, color=color).save(str(path), format="PNG")


def test_extract_image_uses_ocr_method(tmp_path, monkeypatch):
    """Image OCR happy path with pytesseract stubbed out — no binary needed."""
    import pytesseract  # type: ignore

    path = tmp_path / "screenshot.png"
    _build_image(path)

    monkeypatch.setattr(pytesseract, "get_tesseract_version", lambda: "5.0.0")
    monkeypatch.setattr(
        pytesseract, "image_to_string", lambda img, **kw: "OCR'd line one\nLine two"
    )

    text, method = extract_image(path)
    assert method == "ocr"
    assert "OCR'd line one" in text
    assert "Line two" in text


def test_extract_image_dispatch_via_mime(tmp_path, monkeypatch):
    """Dispatcher routes image/* mime to extract_image."""
    import pytesseract  # type: ignore

    path = tmp_path / "x.png"
    _build_image(path)
    monkeypatch.setattr(pytesseract, "get_tesseract_version", lambda: "5.0.0")
    monkeypatch.setattr(pytesseract, "image_to_string", lambda img, **kw: "ok")

    text, method = extract(path, "image/png")
    assert method == "ocr"
    assert text == "ok"


def test_extract_image_missing_binary_raises_with_install_hint(tmp_path, monkeypatch):
    """When tesseract isn't on PATH, surface a clear error — not a stack trace."""
    import pytesseract  # type: ignore

    path = tmp_path / "x.png"
    _build_image(path)

    def _boom():
        raise EnvironmentError("tesseract is not installed")

    monkeypatch.setattr(pytesseract, "get_tesseract_version", _boom)

    with pytest.raises(ExtractionError) as exc_info:
        extract_image(path)
    assert "tesseract" in str(exc_info.value).lower()
    assert "brew install tesseract" in str(exc_info.value)


def test_extract_image_empty_result_is_not_an_error(tmp_path, monkeypatch):
    """A blank image OCR'ing to nothing is valid — return empty string, no raise."""
    import pytesseract  # type: ignore

    path = tmp_path / "blank.png"
    _build_image(path)

    monkeypatch.setattr(pytesseract, "get_tesseract_version", lambda: "5.0.0")
    monkeypatch.setattr(pytesseract, "image_to_string", lambda img, **kw: "")

    text, method = extract_image(path)
    assert text == ""
    assert method == "ocr"


def test_extract_image_ocr_failure_wraps_to_extraction_error(tmp_path, monkeypatch):
    import pytesseract  # type: ignore

    path = tmp_path / "x.png"
    _build_image(path)
    monkeypatch.setattr(pytesseract, "get_tesseract_version", lambda: "5.0.0")

    def _raise(img, **kw):
        raise RuntimeError("OCR engine crashed")

    monkeypatch.setattr(pytesseract, "image_to_string", _raise)
    with pytest.raises(ExtractionError) as exc_info:
        extract_image(path)
    assert "OCR failed" in str(exc_info.value)


def test_extract_image_dispatches_heic_via_extension(tmp_path, monkeypatch):
    """HEIC routes to extract_image even without an image/* MIME — by extension."""
    import pytesseract  # type: ignore

    path = tmp_path / "iphone.heic"
    # We don't actually build a real HEIC; pillow-heif registration is
    # mocked, and we just need a path with the right extension to trigger
    # dispatch + the registration branch in extract_image.
    _build_image(path.with_suffix(".png"))
    path.write_bytes((tmp_path / "iphone.png").read_bytes())

    monkeypatch.setattr(pytesseract, "get_tesseract_version", lambda: "5.0.0")
    monkeypatch.setattr(pytesseract, "image_to_string", lambda img, **kw: "heic body")

    text, method = extract(path, None)
    assert method == "ocr"
    assert text == "heic body"


# ---------------------------------------------------------------------------
# Scanned-PDF OCR fallback
# ---------------------------------------------------------------------------


def test_pdf_ocr_fallback_engages_when_text_layer_thin(tmp_path, monkeypatch):
    """When pdf-text-layer extraction is thin, pdf2image + tesseract take over."""
    from PIL import Image  # type: ignore
    import pytesseract  # type: ignore

    from meeting_minutes.attachments import extractors as extractors_mod

    # Build a "blank" PDF — the writer puts no /Contents text layer.
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    path = tmp_path / "scanned.pdf"
    with path.open("wb") as f:
        writer.write(f)

    # Stub the Poppler render layer so we don't need the binary at test time.
    fake_image = Image.new("RGB", (10, 10), color=(255, 255, 255))

    def _fake_convert(p, dpi=200):
        assert dpi == 200
        return [fake_image]

    monkeypatch.setattr(
        "pdf2image.convert_from_path", _fake_convert,
    )
    monkeypatch.setattr(pytesseract, "get_tesseract_version", lambda: "5.0.0")
    monkeypatch.setattr(
        pytesseract, "image_to_string", lambda img, **kw: "OCR'd page body"
    )

    text, method = extract_pdf(path)
    assert method == "pdf-ocr"
    assert "OCR'd page body" in text
    assert "--- Page 1 ---" in text


def test_pdf_ocr_fallback_returns_text_layer_when_poppler_missing(tmp_path, monkeypatch):
    """No Poppler → caller gets the (possibly empty) text-layer output, no raise."""
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    path = tmp_path / "scanned.pdf"
    with path.open("wb") as f:
        writer.write(f)

    from pdf2image.exceptions import PDFInfoNotInstalledError

    def _fake_convert(p, dpi=200):
        raise PDFInfoNotInstalledError("missing")

    monkeypatch.setattr("pdf2image.convert_from_path", _fake_convert)

    text, method = extract_pdf(path)
    assert method == "pdf-text-layer"
    # No content from the blank PDF, but the call doesn't crash.
    assert text == ""


# ---------------------------------------------------------------------------
# Link extractor
# ---------------------------------------------------------------------------


class _FakeHttpResponse:
    """Tiny stand-in for httpx.Response."""

    def __init__(
        self,
        text: str = "",
        status_code: int = 200,
        content_type: str = "text/html",
    ):
        self.text = text
        self.content = text.encode("utf-8")
        self.status_code = status_code
        self.headers = {"content-type": content_type}


class _FakeHttpClient:
    """Context-manager-compatible httpx.Client stand-in."""

    def __init__(self, response: _FakeHttpResponse):
        self._response = response
        self.last_url: str | None = None

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False

    def get(self, url: str):
        self.last_url = url
        return self._response


@pytest.fixture
def fake_httpx_get(monkeypatch):
    """Replace httpx.Client with one that returns a controllable response."""
    holder: dict[str, _FakeHttpClient] = {}

    def _install(text: str = "", status_code: int = 200, content_type: str = "text/html"):
        client = _FakeHttpClient(_FakeHttpResponse(text, status_code, content_type))
        holder["client"] = client

        import httpx

        def _fake_client(**kwargs):
            return client

        monkeypatch.setattr(httpx, "Client", _fake_client)
        return client

    return _install


def test_extract_link_pulls_readable_text_and_title(fake_httpx_get):
    html = (
        "<html><head><title>Q3 Plan</title>"
        '<meta property="og:image" content="https://example.com/og.png"></head>'
        "<body><article><p>EMEA mid-market drove $12.7M ARR.</p>"
        "<p>Renewal risk in APAC is rising.</p></article></body></html>"
    )
    fake_httpx_get(text=html)

    text, method, metadata = extract_link("https://example.com/article")
    assert method == "link-trafilatura"
    assert "$12.7M ARR" in text
    assert "Renewal risk in APAC" in text
    assert metadata["page_title"] == "Q3 Plan"
    assert metadata["og_image"] == "https://example.com/og.png"


def test_extract_link_rejects_non_html_response(fake_httpx_get):
    fake_httpx_get(text="binary data", content_type="application/zip")
    with pytest.raises(ExtractionError) as exc_info:
        extract_link("https://example.com/file.zip")
    assert "expected HTML" in str(exc_info.value)


def test_extract_link_rejects_http_error_status(fake_httpx_get):
    fake_httpx_get(text="not found", status_code=404)
    with pytest.raises(ExtractionError) as exc_info:
        extract_link("https://example.com/missing")
    assert "HTTP 404" in str(exc_info.value)


def test_extract_link_falls_back_to_crude_strip_when_trafilatura_returns_none(
    fake_httpx_get, monkeypatch,
):
    """If trafilatura can't find an article, the crude strip kicks in."""
    import trafilatura

    monkeypatch.setattr(trafilatura, "extract", lambda *a, **kw: None)
    fake_httpx_get(
        text="<html><body><div>fallback content here</div></body></html>"
    )
    text, method, _ = extract_link("https://example.com")
    assert method == "link-trafilatura"
    assert "fallback content here" in text


def test_extract_link_network_error_wraps(monkeypatch):
    """httpx errors surface as a clean ExtractionError, not a stack trace."""
    import httpx

    class _BoomClient:
        def __init__(self, **kw): ...
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get(self, url):
            raise httpx.ConnectTimeout("timed out")

    monkeypatch.setattr(httpx, "Client", _BoomClient)
    with pytest.raises(ExtractionError) as exc_info:
        extract_link("https://nope.example/")
    assert "Could not fetch URL" in str(exc_info.value)


# ---------------------------------------------------------------------------
# Link API + storage
# ---------------------------------------------------------------------------


def test_add_link_storage_dedupes_by_url(session, meeting_id):
    first = storage_mod.add_link(
        session=session,
        meeting_id=meeting_id,
        url="https://example.com/spec",
        title="Spec",
    )
    session.commit()

    with pytest.raises(DuplicateAttachment) as exc_info:
        storage_mod.add_link(
            session=session,
            meeting_id=meeting_id,
            url="https://example.com/spec",
        )
    assert exc_info.value.attachment_id == first.attachment_id


def test_api_add_link_creates_row(client, meeting_id):
    response = client.post(
        f"/api/meetings/{meeting_id}/attachments/link",
        json={"url": "https://example.com/spec", "title": "Spec doc"},
    )
    assert response.status_code == 202, response.text
    payload = response.json()
    assert payload["kind"] == "link"
    assert payload["title"] == "Spec doc"
    assert payload["status"] == "pending"


def test_api_add_link_rejects_unscheme(client, meeting_id):
    response = client.post(
        f"/api/meetings/{meeting_id}/attachments/link",
        json={"url": "ftp://example.com/file"},
    )
    assert response.status_code == 422
    assert "http" in response.json()["detail"]


def test_api_add_link_404_for_unknown_meeting(client):
    response = client.post(
        "/api/meetings/no-such-meeting/attachments/link",
        json={"url": "https://example.com/"},
    )
    assert response.status_code == 404


def test_api_add_link_dedup_returns_existing(client, meeting_id):
    first = client.post(
        f"/api/meetings/{meeting_id}/attachments/link",
        json={"url": "https://example.com/dedupe"},
    )
    aid = first.json()["attachment_id"]
    second = client.post(
        f"/api/meetings/{meeting_id}/attachments/link",
        json={"url": "https://example.com/dedupe"},
    )
    assert second.status_code in (200, 202)
    assert second.json()["attachment_id"] == aid


# ---------------------------------------------------------------------------
# Storage CRUD
# ---------------------------------------------------------------------------


def test_add_file_persists_row_and_disk(session, data_dir, meeting_id):
    raw = b"some bytes"
    row = storage_mod.add_file(
        session=session,
        data_dir=data_dir,
        meeting_id=meeting_id,
        fileobj=io.BytesIO(raw),
        original_filename="hello.pdf",
        mime_type="application/pdf",
        title="Hello",
    )
    session.commit()

    assert row.attachment_id
    assert row.kind == "file"
    assert row.size_bytes == len(raw)
    assert row.status == "pending"
    assert row.title == "Hello"

    on_disk = storage_mod.original_path(
        data_dir, meeting_id, row.attachment_id, ".pdf"
    )
    assert on_disk.exists()
    assert on_disk.read_bytes() == raw


def test_add_file_dedupe_returns_existing(session, data_dir, meeting_id):
    raw = b"identical content"
    first = storage_mod.add_file(
        session=session,
        data_dir=data_dir,
        meeting_id=meeting_id,
        fileobj=io.BytesIO(raw),
        original_filename="a.pdf",
        mime_type="application/pdf",
    )
    session.commit()

    with pytest.raises(DuplicateAttachment) as exc_info:
        storage_mod.add_file(
            session=session,
            data_dir=data_dir,
            meeting_id=meeting_id,
            fileobj=io.BytesIO(raw),
            original_filename="b.pdf",
            mime_type="application/pdf",
        )
    assert exc_info.value.attachment_id == first.attachment_id


def test_add_file_unknown_meeting_raises(session, data_dir):
    with pytest.raises(ValueError):
        storage_mod.add_file(
            session=session,
            data_dir=data_dir,
            meeting_id="does-not-exist",
            fileobj=io.BytesIO(b"x"),
            original_filename="x.pdf",
            mime_type="application/pdf",
        )


def test_list_for_meeting_orders_by_created(session, data_dir, meeting_id):
    for i in range(3):
        storage_mod.add_file(
            session=session,
            data_dir=data_dir,
            meeting_id=meeting_id,
            fileobj=io.BytesIO(f"content {i}".encode()),
            original_filename=f"file{i}.pdf",
            mime_type="application/pdf",
        )
    session.commit()
    rows = storage_mod.list_for_meeting(session, meeting_id)
    assert len(rows) == 3
    assert rows[0].original_filename == "file0.pdf"
    assert rows[2].original_filename == "file2.pdf"


def test_delete_drops_row_and_files(session, data_dir, meeting_id, tmp_path):
    row = storage_mod.add_file(
        session=session,
        data_dir=data_dir,
        meeting_id=meeting_id,
        fileobj=io.BytesIO(b"goodbye"),
        original_filename="bye.pdf",
        mime_type="application/pdf",
    )
    session.commit()
    aid = row.attachment_id
    on_disk = storage_mod.original_path(data_dir, meeting_id, aid, ".pdf")
    sidecar_path = storage_mod.sidecar_path(data_dir, meeting_id, aid)
    sidecar_path.parent.mkdir(parents=True, exist_ok=True)
    sidecar_path.write_text("placeholder", encoding="utf-8")

    assert storage_mod.delete(session, data_dir, aid) is True
    session.commit()
    assert session.get(AttachmentORM, aid) is None
    assert not on_disk.exists()
    assert not sidecar_path.exists()


def test_delete_unknown_returns_false(session, data_dir):
    assert storage_mod.delete(session, data_dir, "no-such-id") is False


# ---------------------------------------------------------------------------
# Worker
# ---------------------------------------------------------------------------


def test_worker_extracts_pdf_and_writes_sidecar(
    session_factory, data_dir, meeting_id
):
    """End-to-end: row + file on disk → worker → sidecar populated, status=ready.

    Uses a fake LLM so the worker's summary phase doesn't try to call out
    to a real provider. The full extract+summarize round-trip is exercised
    in :func:`test_worker_runs_extraction_and_summary`; this test focuses
    on the extraction half producing a well-formed sidecar.
    """
    session = session_factory()
    try:
        row = storage_mod.add_file(
            session=session,
            data_dir=data_dir,
            meeting_id=meeting_id,
            fileobj=io.BytesIO(_minimal_pdf_bytes("Pipeline-test text")),
            original_filename="doc.pdf",
            mime_type="application/pdf",
        )
        session.commit()
        attachment_id = row.attachment_id
    finally:
        session.close()

    cfg = AppConfig(data_dir=str(data_dir))

    asyncio.run(
        worker_mod.process_attachment(
            cfg, attachment_id,
            session_factory=session_factory,
            llm_client=_FakeLLM(response_text="placeholder summary"),
        )
    )

    # Re-read from a fresh session to see committed state.
    session = session_factory()
    try:
        refreshed = session.get(AttachmentORM, attachment_id)
        assert refreshed is not None
        assert refreshed.status == "ready"

        sidecar = sidecar_mod.parse_attachment_sidecar(
            storage_mod.sidecar_path(data_dir, meeting_id, attachment_id)
        )
        assert sidecar.frontmatter["extraction_method"] == "pdf-text-layer"
        assert "Pipeline-test text" in sidecar.extracted
    finally:
        session.close()


def test_worker_records_error_when_file_missing(
    session_factory, data_dir, meeting_id
):
    """If the original file is gone, worker flips status=error cleanly."""
    session = session_factory()
    try:
        row = storage_mod.add_file(
            session=session,
            data_dir=data_dir,
            meeting_id=meeting_id,
            fileobj=io.BytesIO(b"placeholder"),
            original_filename="x.pdf",
            mime_type="application/pdf",
        )
        session.commit()
        attachment_id = row.attachment_id
        # Delete the on-disk original out from under the worker.
        storage_mod.original_path(data_dir, meeting_id, attachment_id, ".pdf").unlink()
    finally:
        session.close()

    cfg = AppConfig(data_dir=str(data_dir))
    asyncio.run(
        worker_mod.process_attachment(
            cfg, attachment_id, session_factory=session_factory
        )
    )

    session = session_factory()
    try:
        refreshed = session.get(AttachmentORM, attachment_id)
        assert refreshed.status == "error"
        assert refreshed.error and "missing" in refreshed.error.lower()
    finally:
        session.close()


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------


@pytest.fixture
def app(session_factory, data_dir):
    """A FastAPI app with only the attachments router mounted."""
    app = FastAPI()
    app.include_router(router)

    def override_session():
        s = session_factory()
        try:
            yield s
        finally:
            s.close()

    def override_config():
        return AppConfig(data_dir=str(data_dir))

    app.dependency_overrides[get_db_session] = override_session
    app.dependency_overrides[get_config] = override_config
    return app


@pytest.fixture
def client(app, monkeypatch):
    """TestClient with the worker stubbed out — handler tests don't need to
    actually run extraction; that's covered separately."""

    def _no_op_schedule(_config, _attachment_id):
        async def _noop():
            return None

        return asyncio.get_event_loop().create_task(_noop())

    monkeypatch.setattr(worker_mod, "schedule", _no_op_schedule)
    return TestClient(app)


def test_api_upload_creates_row(client, meeting_id, data_dir):
    pdf = _minimal_pdf_bytes("API upload body")
    response = client.post(
        f"/api/meetings/{meeting_id}/attachments",
        files={"file": ("hello.pdf", pdf, "application/pdf")},
        data={"title": "Hello", "caption": "from a test"},
    )
    assert response.status_code == 202, response.text
    payload = response.json()
    assert payload["title"] == "Hello"
    assert payload["caption"] == "from a test"
    assert payload["mime_type"] == "application/pdf"
    assert payload["status"] == "pending"

    # File ended up on disk under the meeting's folder.
    target_dir = data_dir / "attachments" / meeting_id
    assert target_dir.exists()
    files = list(target_dir.iterdir())
    assert any(f.suffix == ".pdf" for f in files)


def test_api_upload_unknown_meeting_404(client):
    response = client.post(
        "/api/meetings/no-such-meeting/attachments",
        files={"file": ("x.pdf", b"data", "application/pdf")},
    )
    assert response.status_code == 404


def test_api_upload_rejects_disallowed_mime(client, meeting_id):
    response = client.post(
        f"/api/meetings/{meeting_id}/attachments",
        files={"file": ("evil.exe", b"MZ\x00\x00", "application/x-msdownload")},
    )
    assert response.status_code == 415


def test_api_upload_dedup_returns_existing(client, meeting_id):
    pdf = _minimal_pdf_bytes("dedup body")
    first = client.post(
        f"/api/meetings/{meeting_id}/attachments",
        files={"file": ("a.pdf", pdf, "application/pdf")},
    )
    assert first.status_code == 202
    aid = first.json()["attachment_id"]

    second = client.post(
        f"/api/meetings/{meeting_id}/attachments",
        files={"file": ("b.pdf", pdf, "application/pdf")},
    )
    # Dedup path returns the existing summary — handler returns 202 default
    # for the route, so we accept either 200 or 202 as long as the id matches.
    assert second.status_code in (200, 202)
    assert second.json()["attachment_id"] == aid


def test_api_list_returns_uploads(client, meeting_id):
    for i in range(2):
        client.post(
            f"/api/meetings/{meeting_id}/attachments",
            files={"file": (f"f{i}.pdf", _minimal_pdf_bytes(f"body {i}"), "application/pdf")},
        )

    response = client.get(f"/api/meetings/{meeting_id}/attachments")
    assert response.status_code == 200
    payload = response.json()
    assert len(payload) == 2
    filenames = sorted(item["original_filename"] for item in payload)
    assert filenames == ["f0.pdf", "f1.pdf"]


def test_api_get_detail_includes_sidecar(
    client, session_factory, data_dir, meeting_id
):
    """If a sidecar exists, the detail endpoint surfaces it."""
    upload = client.post(
        f"/api/meetings/{meeting_id}/attachments",
        files={"file": ("doc.pdf", _minimal_pdf_bytes("body"), "application/pdf")},
    )
    aid = upload.json()["attachment_id"]

    # Stub sidecar so we don't need the worker to actually run.
    sidecar_mod.write_attachment_sidecar(
        storage_mod.sidecar_path(data_dir, meeting_id, aid),
        frontmatter={
            "attachment_id": aid,
            "meeting_id": meeting_id,
            "summary_status": "ready",
        },
        extracted="EXTRACTED",
        summary="Short summary.",
    )

    response = client.get(f"/api/attachments/{aid}")
    assert response.status_code == 200
    payload = response.json()
    assert payload["summary"] == "Short summary."
    assert payload["extracted_text"] == "EXTRACTED"
    assert payload["summary_status"] == "ready"


def test_api_raw_returns_original_bytes(client, meeting_id):
    pdf = _minimal_pdf_bytes("raw body")
    upload = client.post(
        f"/api/meetings/{meeting_id}/attachments",
        files={"file": ("doc.pdf", pdf, "application/pdf")},
    )
    aid = upload.json()["attachment_id"]

    response = client.get(f"/api/attachments/{aid}/raw")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/pdf")
    assert response.content == pdf


def test_api_reprocess_resets_status_and_fires_worker(
    client, session_factory, data_dir, meeting_id, monkeypatch,
):
    """POST /reprocess flips status to 'pending' and schedules the worker."""
    upload = client.post(
        f"/api/meetings/{meeting_id}/attachments",
        files={"file": ("doc.pdf", _minimal_pdf_bytes("body"), "application/pdf")},
    )
    aid = upload.json()["attachment_id"]

    # Manually set status='ready' so the reprocess flip back to 'pending'
    # is observable.
    session = session_factory()
    try:
        row = session.get(AttachmentORM, aid)
        row.status = "ready"
        session.commit()
    finally:
        session.close()

    # Track worker invocations.
    schedule_calls = []
    real_schedule = worker_mod.schedule

    def _spy(cfg, attachment_id):
        schedule_calls.append(attachment_id)
        # Return a no-op task so the handler can await it.
        async def _noop():
            return None
        return asyncio.get_event_loop().create_task(_noop())

    monkeypatch.setattr(worker_mod, "schedule", _spy)

    response = client.post(f"/api/attachments/{aid}/reprocess")
    assert response.status_code == 202, response.text
    payload = response.json()
    assert payload["attachment_id"] == aid

    # Worker was scheduled with the right id.
    assert schedule_calls == [aid]

    # Status reset to 'pending'.
    session = session_factory()
    try:
        assert session.get(AttachmentORM, aid).status == "pending"
    finally:
        session.close()


def test_api_reprocess_unknown_attachment_404(client):
    response = client.post("/api/attachments/no-such-id/reprocess")
    assert response.status_code == 404


def test_api_delete_removes_row(client, session_factory, data_dir, meeting_id):
    upload = client.post(
        f"/api/meetings/{meeting_id}/attachments",
        files={"file": ("doc.pdf", _minimal_pdf_bytes("body"), "application/pdf")},
    )
    aid = upload.json()["attachment_id"]

    response = client.delete(f"/api/attachments/{aid}")
    assert response.status_code == 204

    # Subsequent GET 404s.
    follow = client.get(f"/api/attachments/{aid}")
    assert follow.status_code == 404


# ---------------------------------------------------------------------------
# Summarizer (tier picking + prompt structure)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "size, expected",
    [
        (0, SummaryTier.SHORT),
        (200, SummaryTier.SHORT),
        (499, SummaryTier.SHORT),
        (500, SummaryTier.MEDIUM),
        (4_999, SummaryTier.MEDIUM),
        (5_000, SummaryTier.LONG),
        (29_999, SummaryTier.LONG),
        (30_000, SummaryTier.XLONG),
        (200_000, SummaryTier.XLONG),
    ],
)
def test_summary_tier_thresholds(size, expected):
    text = "x" * size
    assert pick_tier(text) == expected


def test_build_summary_prompt_short_includes_caption_and_tier_instruction():
    req = SummaryRequest(
        title="One slide",
        caption="Q3 ARR slide we discussed at minute 12",
        source="q3.pdf",
        extraction_method="pdf-text-layer",
        extracted_text="ARR: $12.7M",
    )
    system, user, tier, truncated = build_summary_prompt(req)
    assert tier == SummaryTier.SHORT
    assert truncated is False
    assert "CRITICAL RULES" in system
    assert "Q3 ARR slide" in user  # caption surfaces
    assert "CONCISE" in user  # short-tier instruction
    assert "$12.7M" in user
    # Source + title rendered explicitly so the LLM sees the framing.
    assert "Source: q3.pdf" in user
    assert "Title: One slide" in user


def test_build_summary_prompt_long_uses_subheaders_instruction():
    req = SummaryRequest(
        title="Big PDF",
        caption=None,
        source="big.pdf",
        extraction_method="pdf-text-layer",
        extracted_text="x" * 6_000,
    )
    _, user, tier, _ = build_summary_prompt(req)
    assert tier == SummaryTier.LONG
    assert "DETAILED" in user
    assert "###" in user  # subheader guidance


def test_build_summary_prompt_truncates_oversized_input():
    big = "x" * 200_000
    req = SummaryRequest(
        title="Huge", caption=None, source="huge.pdf",
        extraction_method="pdf-text-layer", extracted_text=big,
    )
    _, user, tier, truncated = build_summary_prompt(req)
    assert tier == SummaryTier.XLONG
    assert truncated is True
    assert "[... document truncated ...]" in user
    # We don't blow the prompt up to 200k chars — the tail is replaced.
    assert "[... document truncated ...]" in user
    assert user.count("x") < 110_000


def test_long_tier_prompt_emphasizes_headers_over_bold():
    """Long/xlong tiers explicitly tell the LLM to use ### not **bold**:."""
    req_long = SummaryRequest(
        title="t", caption=None, source="x", extraction_method="pdf-text-layer",
        extracted_text="x" * 6_000,
    )
    _, user_long, tier_long, _ = build_summary_prompt(req_long)
    assert tier_long == SummaryTier.LONG
    assert "Do NOT use" in user_long and "**Heading**:" in user_long
    assert "FORMATTING" in user_long.upper()

    req_xlong = SummaryRequest(
        title="t", caption=None, source="x", extraction_method="pdf-text-layer",
        extracted_text="x" * 60_000,
    )
    _, user_xlong, tier_xlong, _ = build_summary_prompt(req_xlong)
    assert tier_xlong == SummaryTier.XLONG
    assert "Do NOT use" in user_xlong and "**Heading**:" in user_xlong


# ---------------------------------------------------------------------------
# promote_bold_leads_to_headers — post-process pass
# ---------------------------------------------------------------------------


def test_promote_bold_leads_lifts_section_labels_to_h3():
    """`**Heading**: body` at column 0 becomes `### Heading\\n\\nbody`."""
    src = (
        "Executive Summary\n"
        "**Mission**: build a sales engine.\n"
        "**Impact**: $595M pipeline FY26.\n"
    )
    out = promote_bold_leads_to_headers(src)
    assert "### Mission" in out
    assert "### Impact" in out
    assert "build a sales engine." in out
    assert "$595M pipeline FY26." in out
    # Inline body survives, on its own line below the header.
    lines = out.splitlines()
    mission_idx = next(i for i, l in enumerate(lines) if l.strip() == "### Mission")
    assert any("build a sales engine." in l for l in lines[mission_idx + 1 : mission_idx + 4])


def test_promote_bold_leads_leaves_inline_bolds_alone():
    """Bolds that are NOT line-leading + colon should stay as-is."""
    src = (
        "We discussed the **Q3 forecast** in detail. The team is **on track**\n"
        "but the **EMEA renewal risk** remains.\n"
    )
    out = promote_bold_leads_to_headers(src)
    # No ### was inserted — the original bolds are mid-sentence.
    assert "###" not in out
    assert "**Q3 forecast**" in out
    assert "**EMEA renewal risk**" in out


def test_promote_bold_leads_skips_overly_long_bolds():
    """Conservative cap: only short bold-prefixes get promoted."""
    long_bold = "**" + "x" * 100 + "**: body"
    out = promote_bold_leads_to_headers(long_bold)
    # 100-char bold exceeds the 80-char cap — stays as-is.
    assert out == long_bold


def test_promote_bold_leads_idempotent():
    """Running twice produces the same result as running once."""
    src = "**Mission**: build it.\n**Impact**: ship it.\n"
    once = promote_bold_leads_to_headers(src)
    twice = promote_bold_leads_to_headers(once)
    assert once == twice


def test_summarize_attachment_runs_promote_pass():
    """Even when the LLM emits **Heading**:, summarize_attachment promotes it."""
    fake = _FakeLLM(response_text="**Mission**: scale revenue.\n**Impact**: $12.7M ARR.")
    req = SummaryRequest(
        title="t", caption=None, source="x", extraction_method="pdf-text-layer",
        extracted_text="some content",
    )
    result = asyncio.run(summarize_attachment(fake, req))
    assert "### Mission" in result.summary_markdown
    assert "### Impact" in result.summary_markdown


def test_summary_language_is_used_for_every_llm_call():
    """Long documents take several calls; each must ask for the language."""
    systems = []

    class _Recorder(_FakeLLM):
        async def generate(self, prompt, system_prompt=""):
            systems.append(system_prompt)
            return await super().generate(prompt, system_prompt)

    for size in (100, 150_000):
        req = SummaryRequest(
            title="t", caption=None, source="x", extraction_method="pdf-text-layer",
            extracted_text="tekst " * (size // 6 + 1), language="en",
        )
        asyncio.run(summarize_attachment(_Recorder(response_text="ok"), req))
    assert len(systems) > 3
    assert all("Write the summary in English" in s for s in systems)


def test_build_summary_prompt_ocr_marks_skepticism():
    req = SummaryRequest(
        title="Whiteboard photo", caption=None, source="board.png",
        extraction_method="ocr", extracted_text="meeting agenda",
    )
    _, user, _, _ = build_summary_prompt(req)
    assert "OCR output more skeptically" in user


class _FakeLLM:
    """Minimal LLMClient stand-in for summarizer tests.

    Records the calls it received so tests can assert on the prompts the
    summarizer constructed without standing up a real LLM.
    """

    def __init__(self, response_text: str = "Summary body."):
        self.response_text = response_text
        self.calls: list[tuple[str, str]] = []  # (system_prompt, prompt)

    async def generate(self, prompt: str, system_prompt: str = "") -> LLMResponse:
        self.calls.append((system_prompt, prompt))
        return LLMResponse(
            text=self.response_text,
            provider="fake",
            model="fake",
            input_tokens=100,
            output_tokens=50,
            cost_usd=0.0,
            processing_time_seconds=0.01,
        )


def test_summarize_attachment_calls_llm_and_returns_markdown():
    fake = _FakeLLM(response_text="### Bullet\n- one\n- two\n")
    req = SummaryRequest(
        title="t", caption="c", source="s", extraction_method="pdf-text-layer",
        extracted_text="some content here",
    )
    result = asyncio.run(summarize_attachment(fake, req))
    assert result.summary_markdown.startswith("### Bullet")
    assert result.tier == SummaryTier.SHORT
    assert result.truncated is False
    assert len(fake.calls) == 1


def test_summarize_attachment_skips_llm_for_empty_extraction():
    """Calling the LLM with no content wastes tokens; short-circuit instead."""
    fake = _FakeLLM()
    req = SummaryRequest(
        title="empty", caption=None, source="x", extraction_method="ocr",
        extracted_text="",
    )
    result = asyncio.run(summarize_attachment(fake, req))
    assert "Could not extract text" in result.summary_markdown
    assert fake.calls == []


# ---------------------------------------------------------------------------
# Map-reduce summarization (>100k char inputs)
# ---------------------------------------------------------------------------


class _SequencedLLM:
    """Fake LLM that returns a different response per call.

    Useful for map-reduce tests where the map and reduce phases need
    distinguishable responses so we can assert on the orchestration.
    """

    def __init__(self, responses: list[str]):
        self.responses = list(responses)
        self.calls: list[tuple[str, str]] = []

    async def generate(self, prompt: str, system_prompt: str = "") -> LLMResponse:
        self.calls.append((system_prompt, prompt))
        if not self.responses:
            text = f"DEFAULT-RESPONSE-{len(self.calls)}"
        else:
            text = self.responses.pop(0)
        return LLMResponse(
            text=text,
            provider="fake",
            model="fake",
            input_tokens=len(prompt) // 4,
            output_tokens=len(text) // 4,
            cost_usd=0.0,
            processing_time_seconds=0.01,
        )


def test_summarize_attachment_map_reduce_kicks_in_above_threshold():
    """A 200k char document triggers map+reduce with multiple LLM calls."""
    big_text = ("Paragraph with $12.7M ARR mentioned.\n\n" * 6000).strip()
    assert len(big_text) > 100_000

    # Reduce-aware fake: distinguishes the reduce prompt by the
    # _REDUCE_PREAMBLE substring and returns a known final summary.
    final_marker = "### Final synthesis: $12.7M ARR landed Q3."

    class _ReduceAwareLLM(_SequencedLLM):
        async def generate(self, prompt: str, system_prompt: str = "") -> LLMResponse:
            text = (
                final_marker
                if "final summary" in prompt.lower()
                else f"Chunk summary {len(self.calls) + 1} mentions $12.7M."
            )
            self.calls.append((system_prompt, prompt))
            return LLMResponse(
                text=text, provider="fake", model="fake",
                input_tokens=10, output_tokens=10, cost_usd=0.0,
                processing_time_seconds=0.01,
            )

    fake = _ReduceAwareLLM([])
    req = SummaryRequest(
        title="Big PDF", caption=None, source="big.pdf",
        extraction_method="pdf-text-layer", extracted_text=big_text,
    )
    result = asyncio.run(summarize_attachment(fake, req))

    # More than one LLM call: chunks + 1 reduce.
    assert len(fake.calls) > 1
    assert result.tier == SummaryTier.XLONG
    assert result.summary_markdown == final_marker
    # The reduce phase carries the chunk summaries, not the original
    # giant text — verify the reduce prompt is much smaller than the input.
    last_user_prompt = fake.calls[-1][1]
    assert len(last_user_prompt) < len(big_text)
    assert "final summary" in last_user_prompt.lower()


def test_summarize_attachment_caps_chunk_count_and_marks_truncated():
    """Documents that need more chunks than _MAX_MAP_CHUNKS are flagged truncated."""
    from meeting_minutes.attachments.summarizer import _MAP_CHUNK_CHARS, _MAX_MAP_CHUNKS

    # Build a doc large enough to require > _MAX_MAP_CHUNKS chunks.
    huge_text = ("paragraph body.\n\n" * (_MAX_MAP_CHUNKS * _MAP_CHUNK_CHARS // 16))
    # Each "paragraph body.\n\n" is ~17 chars, so this lands well above
    # the cap — paragraph-aware splitting will produce > _MAX_MAP_CHUNKS chunks.

    fake = _SequencedLLM([])  # use default responses
    req = SummaryRequest(
        title="Huge", caption=None, source="huge.pdf",
        extraction_method="pdf-text-layer", extracted_text=huge_text,
    )
    result = asyncio.run(summarize_attachment(fake, req))

    # Number of LLM calls should be exactly _MAX_MAP_CHUNKS map + 1 reduce.
    assert len(fake.calls) == _MAX_MAP_CHUNKS + 1
    assert result.truncated is True
    # The reduce prompt mentions truncation so the final summary doesn't
    # silently lie about completeness.
    last_user_prompt = fake.calls[-1][1]
    assert "tail of the document was skipped" in last_user_prompt.lower() or \
           "longer than what was summarized" in last_user_prompt.lower()


def test_split_into_chunks_paragraph_aware():
    """Splitter prefers paragraph breaks; never produces a chunk over the cap."""
    from meeting_minutes.attachments.summarizer import (
        _MAP_CHUNK_CHARS,
        _split_into_chunks,
    )

    # Each paragraph is ~1100 chars; 50 paragraphs ≈ 55k chars; with a
    # 30k cap that lands at 2 chunks.
    paragraphs = [f"paragraph-{i:03d} " + ("x" * 1100) for i in range(50)]
    text = "\n\n".join(paragraphs)
    chunks = _split_into_chunks(text)

    assert len(chunks) >= 2  # something got split
    for chunk in chunks:
        assert len(chunk) <= _MAP_CHUNK_CHARS
    # Reassembling the chunks with double-newlines should be lossless
    # (modulo joins) — every paragraph survives intact.
    rejoined = "\n\n".join(chunks)
    for paragraph in paragraphs:
        assert paragraph in rejoined


def test_split_into_chunks_handles_pathological_long_paragraph():
    """A single paragraph longer than the cap gets hard-sliced, not dropped."""
    from meeting_minutes.attachments.summarizer import (
        _MAP_CHUNK_CHARS,
        _split_into_chunks,
    )

    text = "x" * (_MAP_CHUNK_CHARS * 3 + 100)
    chunks = _split_into_chunks(text)
    assert sum(len(c) for c in chunks) == len(text)  # nothing dropped
    for chunk in chunks:
        assert len(chunk) <= _MAP_CHUNK_CHARS


def test_build_summary_prompt_tier_override():
    """tier_override forces a specific tier instruction even for short input."""
    req = SummaryRequest(
        title="Short", caption=None, source="x.txt",
        extraction_method="pdf-text-layer", extracted_text="just a few chars",
    )
    _, user, tier, _ = build_summary_prompt(req, tier_override=SummaryTier.XLONG)
    assert tier == SummaryTier.XLONG
    assert "COMPREHENSIVE" in user


# ---------------------------------------------------------------------------
# Worker — full extract + summarize round trip
# ---------------------------------------------------------------------------


def test_worker_runs_extraction_and_summary(
    session_factory, data_dir, meeting_id
):
    """Full worker path: extract → summarize → sidecar populated, status=ready."""
    session = session_factory()
    try:
        row = storage_mod.add_file(
            session=session,
            data_dir=data_dir,
            meeting_id=meeting_id,
            fileobj=io.BytesIO(_minimal_pdf_bytes("Pipeline integration body")),
            original_filename="doc.pdf",
            mime_type="application/pdf",
            title="Integration doc",
            caption="why this matters",
        )
        session.commit()
        attachment_id = row.attachment_id
    finally:
        session.close()

    fake_llm = _FakeLLM(response_text="A grounded summary mentioning $12.7M.")
    cfg = AppConfig(data_dir=str(data_dir))
    asyncio.run(
        worker_mod.process_attachment(
            cfg, attachment_id,
            session_factory=session_factory,
            llm_client=fake_llm,
        )
    )

    session = session_factory()
    try:
        refreshed = session.get(AttachmentORM, attachment_id)
        assert refreshed.status == "ready"

        sidecar = sidecar_mod.parse_attachment_sidecar(
            storage_mod.sidecar_path(data_dir, meeting_id, attachment_id)
        )
        assert sidecar.frontmatter["summary_status"] == "ready"
        assert sidecar.frontmatter["summary_target"] == SummaryTier.SHORT.value
        assert "$12.7M" in sidecar.summary
        assert "Pipeline integration body" in sidecar.extracted
    finally:
        session.close()
    # The summarizer was actually called once; the prompt carried
    # the title and caption from the row.
    assert len(fake_llm.calls) == 1
    _, user_prompt = fake_llm.calls[0]
    assert "Integration doc" in user_prompt
    assert "why this matters" in user_prompt


def test_worker_records_summary_error_but_keeps_row_ready(
    session_factory, data_dir, meeting_id
):
    """Extraction succeeded, summary failed: row is ready, sidecar marks error."""

    class _BoomLLM(_FakeLLM):
        async def generate(self, prompt: str, system_prompt: str = "") -> LLMResponse:  # type: ignore[override]
            raise RuntimeError("LLM provider unreachable")

    session = session_factory()
    try:
        row = storage_mod.add_file(
            session=session,
            data_dir=data_dir,
            meeting_id=meeting_id,
            fileobj=io.BytesIO(_minimal_pdf_bytes("body")),
            original_filename="doc.pdf",
            mime_type="application/pdf",
        )
        session.commit()
        attachment_id = row.attachment_id
    finally:
        session.close()

    cfg = AppConfig(data_dir=str(data_dir))
    asyncio.run(
        worker_mod.process_attachment(
            cfg, attachment_id,
            session_factory=session_factory,
            llm_client=_BoomLLM(),
        )
    )

    session = session_factory()
    try:
        refreshed = session.get(AttachmentORM, attachment_id)
        # Extraction succeeded → row stays ready (no point re-extracting
        # to retry the summary). The summary error is on the sidecar
        # where the UI picks it up.
        assert refreshed.status == "ready"
    finally:
        session.close()

    sidecar = sidecar_mod.parse_attachment_sidecar(
        storage_mod.sidecar_path(data_dir, meeting_id, attachment_id)
    )
    assert sidecar.frontmatter["summary_status"] == "error"
    assert "LLM provider unreachable" in sidecar.frontmatter.get("summary_error", "")


# ---------------------------------------------------------------------------
# Pipeline integration — gather, wait, render, post-append
# ---------------------------------------------------------------------------


def _seed_sidecar(
    data_dir: Path,
    meeting_id: str,
    *,
    attachment_id: str,
    title: str,
    summary_status: str = "ready",
    summary: str = "Some summary.",
    extracted: str = "Some extracted text.",
    source: str = "doc.pdf",
):
    """Helper: write a sidecar file in the meeting's attachments folder."""
    path = storage_mod.sidecar_path(data_dir, meeting_id, attachment_id)
    sidecar_mod.write_attachment_sidecar(
        path,
        frontmatter={
            "attachment_id": attachment_id,
            "meeting_id": meeting_id,
            "kind": "file",
            "title": title,
            "source": source,
            "extraction_method": "pdf-text-layer",
            "summary_status": summary_status,
        },
        extracted=extracted,
        summary=summary,
    )
    return path


def test_gather_entries_returns_empty_when_no_folder(data_dir):
    assert pi_mod.gather_entries(data_dir, "no-such-meeting") == []


def test_gather_entries_reads_sidecars_in_filename_order(data_dir):
    mid = "m-1"
    _seed_sidecar(data_dir, mid, attachment_id="a-aaa", title="First")
    _seed_sidecar(data_dir, mid, attachment_id="a-zzz", title="Last")
    entries = pi_mod.gather_entries(data_dir, mid)
    assert [e.attachment_id for e in entries] == ["a-aaa", "a-zzz"]
    assert entries[0].title == "First"


def test_render_llm_context_block_skips_pending_and_errored(data_dir):
    entries = [
        pi_mod.AttachmentEntry(
            attachment_id="a1", title="Ready", source="r.pdf",
            summary="Body content.", summary_status="ready",
            extraction_method="pdf-text-layer", kind="file",
        ),
        pi_mod.AttachmentEntry(
            attachment_id="a2", title="Pending", source="p.pdf",
            summary="", summary_status="pending",
            extraction_method="pdf-text-layer", kind="file",
        ),
        pi_mod.AttachmentEntry(
            attachment_id="a3", title="Errored", source="e.pdf",
            summary="", summary_status="error",
            extraction_method="pdf-text-layer", kind="file",
        ),
    ]
    block = pi_mod.render_llm_context_block(entries)
    assert "ATTACHED MATERIAL: Ready" in block
    assert "Body content." in block
    assert "Pending" not in block
    assert "Errored" not in block
    # Preamble explains the contract to the LLM.
    assert "ground-truth context" in block


def test_render_llm_context_block_empty_when_nothing_ready():
    assert pi_mod.render_llm_context_block([]) == ""


def test_wait_for_pending_returns_when_none_pending(data_dir):
    mid = "m-1"
    _seed_sidecar(data_dir, mid, attachment_id="a1", title="One",
                  summary_status="ready")
    entries = asyncio.run(
        pi_mod.wait_for_pending(data_dir, mid, timeout_s=2.0)
    )
    assert len(entries) == 1


def test_wait_for_pending_times_out(data_dir):
    """A persistently-pending sidecar means the pipeline can't wait forever."""
    mid = "m-1"
    _seed_sidecar(data_dir, mid, attachment_id="a1", title="Stuck",
                  summary_status="pending")
    entries = asyncio.run(
        pi_mod.wait_for_pending(data_dir, mid, timeout_s=0.2,
                                poll_interval_s=0.05)
    )
    # Returns whatever was on disk at the deadline; doesn't raise.
    assert len(entries) == 1
    assert entries[0].summary_status == "pending"


def test_append_attachments_section_writes_md_and_json(tmp_path):
    """Updates both .md and .json so DB ingestion picks up the appended block."""
    minutes_dir = tmp_path / "data" / "minutes"
    minutes_dir.mkdir(parents=True)
    md_path = minutes_dir / "m-1.md"
    json_path = minutes_dir / "m-1.json"
    md_path.write_text("# Title\n\n## Summary\nbody\n", encoding="utf-8")
    json_path.write_text(
        '{"meeting_id": "m-1", "minutes_markdown": "# Title\\n\\n## Summary\\nbody\\n"}',
        encoding="utf-8",
    )

    entries = [
        pi_mod.AttachmentEntry(
            attachment_id="a1", title="Slide deck", source="deck.pdf",
            summary="Key takeaways: $12.7M ARR.", summary_status="ready",
            extraction_method="pdf-text-layer", kind="file",
        ),
    ]
    final = pi_mod.append_attachments_section_to_files(
        tmp_path / "data", "m-1", entries,
    )
    assert final is not None
    assert "## Attachments" in final
    assert "Slide deck" in final
    assert "$12.7M ARR" in final
    assert "[View source](/api/attachments/a1/raw)" in final

    # Both files reflect the change.
    assert "## Attachments" in md_path.read_text(encoding="utf-8")
    json_data = json.loads(json_path.read_text(encoding="utf-8"))
    assert "## Attachments" in json_data["minutes_markdown"]


def test_append_attachments_section_idempotent(tmp_path):
    """Two consecutive calls converge — no duplicated section."""
    minutes_dir = tmp_path / "data" / "minutes"
    minutes_dir.mkdir(parents=True)
    md_path = minutes_dir / "m-1.md"
    md_path.write_text("# Title\n\nbody\n", encoding="utf-8")
    entries = [
        pi_mod.AttachmentEntry(
            attachment_id="a1", title="Doc", source="d.pdf",
            summary="Body 1.", summary_status="ready",
            extraction_method="pdf-text-layer", kind="file",
        ),
    ]
    pi_mod.append_attachments_section_to_files(tmp_path / "data", "m-1", entries)
    pi_mod.append_attachments_section_to_files(tmp_path / "data", "m-1", entries)

    md = md_path.read_text(encoding="utf-8")
    assert md.count("## Attachments") == 1
    assert md.count("Body 1.") == 1


def test_append_attachments_section_replaces_stale_block_after_change(tmp_path):
    """When the attachments list changes, the rendered section reflects only the new state."""
    minutes_dir = tmp_path / "data" / "minutes"
    minutes_dir.mkdir(parents=True)
    md_path = minutes_dir / "m-1.md"
    md_path.write_text("# Title\n\nbody\n", encoding="utf-8")

    initial = [
        pi_mod.AttachmentEntry(
            attachment_id="a1", title="Old", source="o.pdf",
            summary="Old summary.", summary_status="ready",
            extraction_method="pdf-text-layer", kind="file",
        ),
    ]
    pi_mod.append_attachments_section_to_files(tmp_path / "data", "m-1", initial)
    assert "Old summary." in md_path.read_text(encoding="utf-8")

    updated = [
        pi_mod.AttachmentEntry(
            attachment_id="a2", title="New", source="n.pdf",
            summary="New summary.", summary_status="ready",
            extraction_method="pdf-text-layer", kind="file",
        ),
    ]
    pi_mod.append_attachments_section_to_files(tmp_path / "data", "m-1", updated)
    md = md_path.read_text(encoding="utf-8")
    assert "Old summary." not in md
    assert "New summary." in md


def test_append_attachments_section_handles_errored_summary(tmp_path):
    """Errored summary still gets a row in the rendered section, with a clear note."""
    minutes_dir = tmp_path / "data" / "minutes"
    minutes_dir.mkdir(parents=True)
    md_path = minutes_dir / "m-1.md"
    md_path.write_text("# Title\n\nbody\n", encoding="utf-8")

    entries = [
        pi_mod.AttachmentEntry(
            attachment_id="a1", title="Failed", source="f.pdf",
            summary="", summary_status="error",
            extraction_method="ocr", kind="image",
        ),
    ]
    pi_mod.append_attachments_section_to_files(tmp_path / "data", "m-1", entries)
    md = md_path.read_text(encoding="utf-8")
    assert "Failed" in md
    assert "Summary failed" in md


# ---------------------------------------------------------------------------
# FTS5 + embeddings (phase 2)
# ---------------------------------------------------------------------------


def test_fts_reindex_includes_attachment_extracted_text(
    session_factory, data_dir, meeting_id,
):
    """Keyword search should hit content from attached PDFs / DOCX / OCR."""
    from meeting_minutes.system3.search import SearchEngine
    from sqlalchemy import text as sql_text

    # Seed two sidecars under the meeting's attachment folder. Each
    # carries a unique phrase so we can prove FTS sees it.
    _seed_sidecar(
        data_dir, meeting_id,
        attachment_id="att-pdf",
        title="Forecast deck",
        extracted="ARR landed at $12.7M zorblaxsentinel.",
        summary="Brief.",
    )
    _seed_sidecar(
        data_dir, meeting_id,
        attachment_id="att-doc",
        title="Risks memo",
        extracted="Mention of EMEA renewal slippage gronkulussentinel.",
        summary="Brief.",
    )

    # Minimal meeting+minutes row so reindex_meeting has somewhere to
    # write FTS rows for. Skip the full storage layer — direct ORM
    # writes are enough for this test.
    from meeting_minutes.system3.db import MinutesORM

    session = session_factory()
    try:
        m = session.get(MeetingORM, meeting_id)
        m.minutes = MinutesORM(
            meeting_id=meeting_id,
            minutes_id="mid-1",
            markdown_content="# Test minutes\nbody body body.",
            summary="x",
            generated_at=datetime.now(timezone.utc),
            llm_model="x",
        )
        session.commit()

        engine = SearchEngine(session)
        engine.reindex_meeting(meeting_id, data_dir=data_dir)

        # Look up via the FTS table directly to avoid the rest of the
        # SearchEngine surface (filters, ranking) — just prove the text
        # is in the index.
        for keyword in ("zorblaxsentinel", "gronkulussentinel"):
            row = session.execute(
                sql_text(
                    "SELECT meeting_id FROM meetings_fts "
                    "WHERE meetings_fts MATCH :q"
                ),
                {"q": keyword},
            ).fetchone()
            assert row is not None, f"FTS missed {keyword!r}"
            assert row[0] == meeting_id
    finally:
        session.close()


def test_fts_reindex_without_data_dir_skips_attachments(
    session_factory, data_dir, meeting_id,
):
    """Existing callers that don't pass data_dir keep working unchanged."""
    from meeting_minutes.system3.search import SearchEngine
    from meeting_minutes.system3.db import MinutesORM

    _seed_sidecar(
        data_dir, meeting_id,
        attachment_id="att-x",
        title="t", extracted="shouldnotbeindexedsentinel", summary="x",
    )

    session = session_factory()
    try:
        session.get(MeetingORM, meeting_id).minutes = MinutesORM(
            meeting_id=meeting_id, minutes_id="mid-2",
            markdown_content="just minutes body", summary="x",
            generated_at=datetime.now(timezone.utc), llm_model="x",
        )
        session.commit()

        engine = SearchEngine(session)
        engine.reindex_meeting(meeting_id)  # data_dir omitted

        from sqlalchemy import text as sql_text
        row = session.execute(
            sql_text("SELECT 1 FROM meetings_fts WHERE meetings_fts MATCH :q"),
            {"q": "shouldnotbeindexedsentinel"},
        ).fetchone()
        assert row is None
    finally:
        session.close()


def test_embedding_chunk_meeting_includes_attachment_summaries(data_dir, meeting_id):
    """Ready attachments contribute one chunk_type='attachment_summary' chunk each."""
    from meeting_minutes.embeddings import EmbeddingEngine

    # Two ready, one pending — only the ready ones should be embedded.
    _seed_sidecar(
        data_dir, meeting_id,
        attachment_id="a-ready-1", title="Q3 forecast",
        summary="Q3 ARR landed at $12.7M.",
        summary_status="ready",
    )
    _seed_sidecar(
        data_dir, meeting_id,
        attachment_id="a-ready-2", title="Risks memo",
        summary="EMEA renewal risk.",
        summary_status="ready",
    )
    _seed_sidecar(
        data_dir, meeting_id,
        attachment_id="a-pending", title="Pending one",
        summary="", summary_status="pending",
    )

    engine = EmbeddingEngine.__new__(EmbeddingEngine)  # skip model load
    chunks = engine.chunk_meeting(meeting_id, data_dir)

    attachment_chunks = [c for c in chunks if c["chunk_type"] == "attachment_summary"]
    assert len(attachment_chunks) == 2
    titles_seen = {c["text"].split("]")[0] for c in attachment_chunks}
    assert "[Attachment: Q3 forecast" in titles_seen
    assert "[Attachment: Risks memo" in titles_seen
    # Pending attachment is NOT embedded — its summary would be empty,
    # and embedding empty/draft text would pollute chat retrieval.
    assert all("Pending one" not in c["text"] for c in attachment_chunks)


# ---------------------------------------------------------------------------
# Attachment-aware speaker rename (phase 2)
# ---------------------------------------------------------------------------


def test_render_for_speaker_rename_skips_unready():
    entries = [
        pi_mod.AttachmentEntry(
            attachment_id="a1", title="Title slide deck", source="deck.pdf",
            summary="Presented by Alice Smith. Q3 metrics.",
            summary_status="ready",
            extraction_method="pdf-text-layer", kind="file",
        ),
        pi_mod.AttachmentEntry(
            attachment_id="a2", title="Pending one", source="x.pdf",
            summary="", summary_status="pending",
            extraction_method="pdf-text-layer", kind="file",
        ),
    ]
    block = pi_mod.render_for_speaker_rename(entries)
    assert "Title slide deck" in block
    assert "Alice Smith" in block
    assert "Pending one" not in block
    # No "ground-truth" preamble — the speaker rename prompt has its own
    # framing.
    assert "ground-truth" not in block


def test_render_for_speaker_rename_empty_for_no_ready_entries():
    assert pi_mod.render_for_speaker_rename([]) == ""


def test_infer_speaker_names_uses_attachment_context_when_external_notes_empty():
    """attachment_context is sufficient signal — don't bail when external_notes is empty."""
    from meeting_minutes.system2.speaker_rename import infer_speaker_names

    fake = _FakeLLM(response_text='{"SPEAKER_00": "Alice Smith"}')
    mapping = asyncio.run(infer_speaker_names(
        llm=fake,
        current_labels=["SPEAKER_00", "SPEAKER_01"],
        transcript_sample="SPEAKER_00: hi\nSPEAKER_01: hello",
        external_notes="",
        attachment_context="### Title slide\nPresented by Alice Smith.",
    ))
    assert mapping == {"SPEAKER_00": "Alice Smith"}
    # The attachment context was actually included in the prompt.
    assert len(fake.calls) == 1
    _, user_prompt = fake.calls[0]
    assert "Alice Smith" in user_prompt
    assert "C. Attached materials" in user_prompt


def test_infer_speaker_names_bails_when_both_sources_empty():
    """No external notes AND no attachments → no LLM call."""
    from meeting_minutes.system2.speaker_rename import infer_speaker_names

    fake = _FakeLLM()
    mapping = asyncio.run(infer_speaker_names(
        llm=fake,
        current_labels=["SPEAKER_00"],
        transcript_sample="SPEAKER_00: hi",
        external_notes="",
        attachment_context="",
    ))
    assert mapping == {}
    assert fake.calls == []


def test_infer_speaker_names_carries_both_sources_into_prompt():
    """When both external_notes AND attachment_context are present, both surface."""
    from meeting_minutes.system2.speaker_rename import infer_speaker_names

    fake = _FakeLLM(response_text='{"SPEAKER_00": "Alice"}')
    asyncio.run(infer_speaker_names(
        llm=fake,
        current_labels=["SPEAKER_00"],
        transcript_sample="SPEAKER_00: hi",
        external_notes="meeting attendees: Alice, Bob",
        attachment_context="### Slides\nPresented by Alice Smith.",
    ))
    _, user_prompt = fake.calls[0]
    assert "B. External notes" in user_prompt
    assert "C. Attached materials" in user_prompt
    assert "meeting attendees" in user_prompt
    assert "Presented by Alice Smith" in user_prompt
    # The prompt explicitly tells the LLM to weight attachments lower.
    assert "weaker evidence" in user_prompt.lower() or "tie-breaker" in user_prompt.lower()


def test_embedding_chunk_meeting_empty_when_no_attachments(data_dir, meeting_id):
    """No attachments folder is fine — no attachment_summary chunks emitted."""
    from meeting_minutes.embeddings import EmbeddingEngine

    engine = EmbeddingEngine.__new__(EmbeddingEngine)
    chunks = engine.chunk_meeting(meeting_id, data_dir)
    assert all(c["chunk_type"] != "attachment_summary" for c in chunks)


def test_append_attachments_section_empty_strips_stale_block(tmp_path):
    """Calling with no entries removes any prior section but doesn't add a new one."""
    minutes_dir = tmp_path / "data" / "minutes"
    minutes_dir.mkdir(parents=True)
    md_path = minutes_dir / "m-1.md"
    md_path.write_text(
        "# Title\n\nbody\n\n## Attachments\n\n### Stale\nOld.\n",
        encoding="utf-8",
    )
    final = pi_mod.append_attachments_section_to_files(
        tmp_path / "data", "m-1", []
    )
    assert final is None
    md = md_path.read_text(encoding="utf-8")
    assert "## Attachments" not in md
    assert "Stale" not in md
    assert "body" in md  # rest of the file untouched


# ---------------------------------------------------------------------------
# The type of an upload is read from its content, not from what the sender says
# ---------------------------------------------------------------------------

_EPS_BYTES = b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 10 10\n%%EndComments\n"


def _png_bytes() -> bytes:
    from PIL import Image  # type: ignore

    buf = io.BytesIO()
    Image.new("RGB", (20, 10), color=(255, 255, 255)).save(buf, format="PNG")
    return buf.getvalue()


def _zip_bytes(*names: str) -> bytes:
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name in names:
            archive.writestr(name, "<xml/>")
    return buf.getvalue()


@pytest.mark.parametrize(
    "content, expected",
    [
        (lambda: _minimal_pdf_bytes("x"), "application/pdf"),
        (_png_bytes, "image/png"),
        (lambda: b"\xff\xd8\xff\xe0\x00\x10JFIF\x00", "image/jpeg"),
        (lambda: b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic", "image/heic"),
        (
            lambda: _zip_bytes("[Content_Types].xml", "word/document.xml"),
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ),
        (
            lambda: _zip_bytes("[Content_Types].xml", "ppt/presentation.xml"),
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        ),
        (lambda: _zip_bytes("payload.exe"), None),  # a ZIP, but not an Office file
        (lambda: b"PK\x03\x04 not really a zip", None),
        (lambda: _EPS_BYTES, None),
        (lambda: b"MZ\x00\x00", None),
        (lambda: b"\x00\x00\x00\x18ftypavif\x00\x00\x00\x00", None),
        (lambda: b"", None),
    ],
)
def test_detect_mime_goes_by_content(content, expected):
    from meeting_minutes.attachments.sniff import detect_mime

    fileobj = io.BytesIO(content())
    assert detect_mime(fileobj) == expected
    assert fileobj.tell() == 0, "the file must be left at its start for the upload"


def test_api_upload_refuses_file_that_only_claims_to_be_an_image(client, meeting_id, data_dir):
    response = client.post(
        f"/api/meetings/{meeting_id}/attachments",
        files={"file": ("screenshot.png", _EPS_BYTES, "image/png")},
    )
    assert response.status_code == 415
    assert not (data_dir / "attachments" / meeting_id).exists()


def test_api_upload_records_the_type_found_in_the_file(client, meeting_id):
    """A PNG sent as a PDF is stored, and later read, as the image it is."""
    response = client.post(
        f"/api/meetings/{meeting_id}/attachments",
        files={"file": ("report.pdf", _png_bytes(), "application/pdf")},
    )
    assert response.status_code == 202, response.text
    assert response.json()["mime_type"] == "image/png"
    assert response.json()["kind"] == "image"


def test_api_upload_accepts_generic_content_type(client, meeting_id):
    response = client.post(
        f"/api/meetings/{meeting_id}/attachments",
        files={"file": ("doc.pdf", _minimal_pdf_bytes("body"), "application/octet-stream")},
    )
    assert response.status_code == 202, response.text
    assert response.json()["mime_type"] == "application/pdf"


def test_api_upload_refuses_oversized_file_before_storing_it(app, client, meeting_id, data_dir):
    from meeting_minutes.config import AttachmentsConfig

    app.dependency_overrides[get_config] = lambda: AppConfig(
        data_dir=str(data_dir), attachments=AttachmentsConfig(max_file_size_mb=0)
    )
    response = client.post(
        f"/api/meetings/{meeting_id}/attachments",
        files={"file": ("doc.pdf", _minimal_pdf_bytes("body"), "application/pdf")},
    )
    assert response.status_code == 413
    assert not (data_dir / "attachments" / meeting_id).exists()
    assert client.get(f"/api/meetings/{meeting_id}/attachments").json() == []


def test_extract_goes_by_recorded_type_over_file_name(tmp_path, monkeypatch):
    import pytesseract  # type: ignore

    path = tmp_path / "report.pdf"
    path.write_bytes(_png_bytes())
    monkeypatch.setattr(pytesseract, "get_tesseract_version", lambda: "5.0.0")
    monkeypatch.setattr(pytesseract, "image_to_string", lambda img, **kw: "from the image")

    assert extract(path, "image/png") == ("from the image", "ocr")


@pytest.mark.parametrize("real_format", ["TIFF", "GIF", "BMP", "ICO"])
def test_extract_image_reads_only_png_jpeg_heic(tmp_path, monkeypatch, real_format):
    """Pillow decides the decoder from content; a ".png" in another format
    must not reach that format's decoder."""
    import pytesseract  # type: ignore
    from PIL import Image  # type: ignore

    path = tmp_path / "screenshot.png"
    Image.new("RGB", (32, 32), color=(255, 255, 255)).save(str(path), format=real_format)
    monkeypatch.setattr(pytesseract, "get_tesseract_version", lambda: "5.0.0")
    monkeypatch.setattr(pytesseract, "image_to_string", lambda img, **kw: "should not get here")

    with pytest.raises(ExtractionError) as exc_info:
        extract_image(path)
    assert "OCR failed" in str(exc_info.value)


def test_extract_image_still_reads_jpeg(tmp_path, monkeypatch):
    import pytesseract  # type: ignore
    from PIL import Image  # type: ignore

    path = tmp_path / "photo.jpg"
    Image.new("RGB", (32, 32), color=(255, 255, 255)).save(str(path), format="JPEG")
    monkeypatch.setattr(pytesseract, "get_tesseract_version", lambda: "5.0.0")
    monkeypatch.setattr(pytesseract, "image_to_string", lambda img, **kw: "jpeg text")

    assert extract_image(path) == ("jpeg text", "ocr")
