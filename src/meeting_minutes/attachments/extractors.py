"""Per-kind text extraction.

Covers PDF text-layer, image OCR, DOCX, and PPTX. Scanned-PDF OCR
fallback (rendering pages via Poppler then OCRing them) and link-fetch
land in a later batch — see ``specs/09-attachments.md`` for the table.

Each extractor returns ``(extracted_text, extraction_method)``. The
``extraction_method`` string is recorded on the sidecar frontmatter so
future readers can tell *how* the text came to be — used by the
summarizer prompt to mark OCR output as skeptical, and useful for
debugging when a summary is unexpectedly thin.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable

_LOG = logging.getLogger(__name__)

# MIME types we explicitly recognize. Anything outside this set falls
# through to the extension dispatcher; the upload handler enforces a
# stricter allowlist already, so we don't need to police that here.
_PDF_MIME = "application/pdf"
_DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_PPTX_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"

# Image extensions we OCR. ``.heic`` is supported via the ``pillow-heif``
# Pillow plugin which we register lazily inside :func:`extract_image`.
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".heic"}

# When the PDF text layer returns fewer than this many characters per
# page on average, we treat the document as scanned and fall back to
# rendering+OCR. The threshold is empirical: blank-template PDFs from
# Word produce ~30 chars of footer per page; real text pages produce
# hundreds.
_SCANNED_PDF_THRESHOLD_CHARS_PER_PAGE = 50


class ExtractionError(RuntimeError):
    """Raised when extraction fails for any reason. Worker turns this into
    a sidecar ``summary_status: error`` and a DB ``status='error'``.
    """


def extract(path: Path, mime_type: str | None) -> tuple[str, str]:
    """Dispatch to the right extractor by mime type.

    Falls back on file extension when ``mime_type`` is missing or
    unrecognized — clients sometimes upload PDFs with a generic
    ``application/octet-stream``.
    """
    handler = _resolve_handler(path, mime_type)
    if handler is None:
        raise ExtractionError(
            f"No extractor for mime={mime_type!r} ext={path.suffix!r}"
        )
    return handler(path)


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------


def _resolve_handler(
    path: Path, mime_type: str | None
) -> Callable[[Path], tuple[str, str]] | None:
    # The recorded type was read from the file's content at upload, so it
    # wins over the name: a PNG called "report.pdf" is an image.
    if mime_type == _PDF_MIME:
        return extract_pdf
    if mime_type == _DOCX_MIME:
        return extract_docx
    if mime_type == _PPTX_MIME:
        return extract_pptx
    if mime_type and mime_type.startswith("image/"):
        return extract_image

    ext = path.suffix.lower()
    if ext == ".pdf":
        return extract_pdf
    if ext == ".docx":
        return extract_docx
    if ext == ".pptx":
        return extract_pptx
    if ext in _IMAGE_EXTS:
        return extract_image
    return None


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------


def extract_pdf(path: Path) -> tuple[str, str]:
    """Extract text from a PDF's text layer.

    Returns ``(text, "pdf-text-layer")``. Pages are joined with a clear
    ``--- Page N ---`` separator so the summarizer can refer to specific
    pages later.

    If the text layer is empty or near-empty (a scanned PDF), the OCR
    fallback in the next batch will take over. For now we surface what
    pypdf gives us — possibly empty — and log a warning. Empty extractions
    still produce a valid sidecar; the summarizer will note "no text
    extracted" when it runs.
    """
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise ExtractionError(
            "pypdf is not installed. Run `pip install pypdf>=4.0.0` "
            "or reinstall the project to pick up the new dependency."
        ) from exc

    try:
        reader = PdfReader(str(path))
    except Exception as exc:
        raise ExtractionError(f"Could not open PDF: {exc}") from exc

    if reader.is_encrypted:
        # Try the empty password — some PDFs are "encrypted" with no
        # password, which pypdf surfaces as is_encrypted=True until you
        # decrypt with "". If that fails, give up cleanly.
        try:
            reader.decrypt("")
        except Exception:
            raise ExtractionError("PDF is password-protected; cannot extract.")

    pages: list[str] = []
    for idx, page in enumerate(reader.pages, start=1):
        try:
            page_text = page.extract_text() or ""
        except Exception as exc:
            _LOG.warning("PDF %s: page %d extraction failed: %s", path.name, idx, exc)
            page_text = ""
        if page_text.strip():
            pages.append(f"--- Page {idx} ---\n{page_text.strip()}")

    body = "\n\n".join(pages)
    page_count = max(1, len(reader.pages))
    avg_per_page = len(body) // page_count

    # Scanned-PDF fallback: thin/empty text layer triggers a render+OCR
    # pass. We only do this when pdf2image and pytesseract are both
    # available; otherwise we surface what we have (possibly empty)
    # rather than crash.
    if avg_per_page < _SCANNED_PDF_THRESHOLD_CHARS_PER_PAGE:
        _LOG.info(
            "PDF %s: thin text layer (%d chars/page) — trying OCR fallback",
            path.name,
            avg_per_page,
        )
        ocr_body = _try_pdf_ocr_fallback(path)
        if ocr_body is not None:
            return ocr_body, "pdf-ocr"
        _LOG.info(
            "PDF %s: OCR fallback unavailable; returning text-layer output as-is",
            path.name,
        )

    return body, "pdf-text-layer"


def _try_pdf_ocr_fallback(path: Path) -> str | None:
    """Render each page to a PIL image and OCR it.

    Returns ``None`` when the toolchain isn't available (poppler binary
    or pytesseract Python package missing) — caller falls back to the
    text-layer result. Returns the joined OCR text otherwise (possibly
    empty if the pages truly contain no text).

    Failures during a single page are logged and skipped; we'd rather
    return a partial result than crash on a malformed page.
    """
    try:
        from pdf2image import convert_from_path  # type: ignore
        from pdf2image.exceptions import PDFInfoNotInstalledError  # type: ignore
        import pytesseract  # type: ignore
    except ImportError as exc:
        _LOG.info("PDF OCR fallback skipped — missing dep: %s", exc)
        return None

    if not _tesseract_binary_available(pytesseract):
        _LOG.info("PDF OCR fallback skipped — tesseract binary missing")
        return None

    try:
        images = convert_from_path(str(path), dpi=200)
    except PDFInfoNotInstalledError:
        _LOG.info("PDF OCR fallback skipped — poppler binary not installed")
        return None
    except Exception as exc:  # noqa: BLE001
        _LOG.warning("pdf2image render failed for %s: %s", path.name, exc)
        return None

    pages: list[str] = []
    for idx, img in enumerate(images, start=1):
        try:
            text = (pytesseract.image_to_string(img) or "").strip()
        except Exception as exc:  # noqa: BLE001
            _LOG.warning("OCR of page %d failed for %s: %s", idx, path.name, exc)
            continue
        if text:
            pages.append(f"--- Page {idx} ---\n{text}")

    return "\n\n".join(pages)


# ---------------------------------------------------------------------------
# DOCX
# ---------------------------------------------------------------------------


def extract_docx(path: Path) -> tuple[str, str]:
    """Extract text from a DOCX in document order.

    Walks paragraphs and tables top-to-bottom so the summarizer sees
    content in the same flow the author wrote it. Tables get rendered
    as ``| col1 | col2 |``-style markdown rows — pleasant to read in
    the sidecar and carries enough structure for the LLM to recognize
    they were a table.

    ``python-docx`` is a direct dep, so an ImportError here is a real
    install problem. Surface it as ExtractionError with a clear message.
    """
    try:
        from docx import Document  # type: ignore
    except ImportError as exc:
        raise ExtractionError(
            "python-docx is not installed. Reinstall the project to pick "
            "up the new dependency."
        ) from exc

    try:
        doc = Document(str(path))
    except Exception as exc:
        raise ExtractionError(f"Could not open DOCX: {exc}") from exc

    parts: list[str] = []
    body = doc.element.body  # underlying lxml element preserves doc order

    # python-docx doesn't expose paragraphs+tables in document order
    # via its high-level API — walking the underlying XML is the
    # supported workaround. Each w:p / w:tbl child we hit gets mapped
    # back to its high-level wrapper.
    from docx.oxml.ns import qn  # type: ignore
    from docx.table import Table  # type: ignore
    from docx.text.paragraph import Paragraph  # type: ignore

    for child in body.iterchildren():
        if child.tag == qn("w:p"):
            text = Paragraph(child, doc).text
            if text.strip():
                parts.append(text)
        elif child.tag == qn("w:tbl"):
            parts.append(_render_docx_table(Table(child, doc)))

    body_text = "\n\n".join(parts)
    if not body_text.strip():
        _LOG.info("DOCX %s: no text extracted (empty document?)", path.name)
    return body_text, "docx"


def _render_docx_table(table) -> str:
    """Render a python-docx ``Table`` as a simple markdown table.

    No header detection — DOCX tables don't necessarily have a header
    row, and we'd rather render every row honestly than guess wrong and
    hide content. Cells with line breaks are flattened to a single line
    so the table renders cleanly.
    """
    rows: list[str] = []
    for row in table.rows:
        cells = [
            " ".join(cell.text.split())  # collapse whitespace
            for cell in row.cells
        ]
        rows.append("| " + " | ".join(cells) + " |")
    return "\n".join(rows) if rows else ""


# ---------------------------------------------------------------------------
# PPTX
# ---------------------------------------------------------------------------


def extract_pptx(path: Path) -> tuple[str, str]:
    """Extract text from a PPTX, slide by slide.

    Each slide is rendered as ``--- Slide N: <title> ---`` followed by
    body shapes and speaker notes. Speaker notes are critical context
    that the summarizer would otherwise miss — they're often where the
    presenter parked the actual narrative for a slide that visually
    contains only a chart or a one-liner.
    """
    try:
        from pptx import Presentation  # type: ignore
    except ImportError as exc:
        raise ExtractionError(
            "python-pptx is not installed. Reinstall the project to pick "
            "up the new dependency."
        ) from exc

    try:
        prs = Presentation(str(path))
    except Exception as exc:
        raise ExtractionError(f"Could not open PPTX: {exc}") from exc

    blocks: list[str] = []
    for idx, slide in enumerate(prs.slides, start=1):
        title = _pptx_slide_title(slide)
        header = f"--- Slide {idx}" + (f": {title}" if title else "") + " ---"
        body_lines: list[str] = []

        for shape in slide.shapes:
            # ``has_text_frame`` is the safe accessor — placeholders,
            # text boxes, and grouped shapes all expose it. We skip the
            # title shape (already rendered in the header) to avoid
            # duplicate output.
            if not getattr(shape, "has_text_frame", False):
                continue
            if shape == slide.shapes.title:
                continue
            text = shape.text_frame.text.strip()
            if text:
                body_lines.append(text)

        notes_text = ""
        if slide.has_notes_slide:
            notes_text = (slide.notes_slide.notes_text_frame.text or "").strip()
        if notes_text:
            body_lines.append(f"_Speaker notes:_\n{notes_text}")

        if body_lines:
            blocks.append(header + "\n" + "\n\n".join(body_lines))
        else:
            blocks.append(header + "\n_(no text content)_")

    body = "\n\n".join(blocks)
    if not body.strip():
        _LOG.info("PPTX %s: no text content found", path.name)
    return body, "pptx"


def _pptx_slide_title(slide) -> str:
    """Return the slide's title text, or ``""`` if no title placeholder."""
    title_shape = slide.shapes.title
    if title_shape is None:
        return ""
    try:
        return (title_shape.text_frame.text or "").strip()
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# Image OCR
# ---------------------------------------------------------------------------


def extract_image(path: Path) -> tuple[str, str]:
    """OCR an image file via pytesseract.

    Requires the ``tesseract`` binary on PATH (the Python wrapper shells
    out to it). When the binary is missing we surface a clear install
    hint so the user can fix it themselves rather than seeing a generic
    "command not found".

    Returns ``("", "ocr")`` for images that produce no text — a
    decorative screenshot is still a valid attachment, the summarizer
    just gets nothing to ground on. Empty results are fine.
    """
    try:
        import pytesseract  # type: ignore
        from PIL import Image  # type: ignore
    except ImportError as exc:
        raise ExtractionError(
            "pytesseract or Pillow is not installed. Reinstall the project "
            "to pick up the new dependencies."
        ) from exc

    # Pillow picks a decoder from the file's content, whatever its name
    # says, and knows some forty formats: a ".png" that is really EPS, TIFF
    # or FlashPix would reach that format's decoder. Only these may be read.
    formats = ["PNG", "JPEG"]

    # HEIC (iPhone screenshots) comes from the pillow-heif plugin. A missing
    # plugin only matters for HEIC inputs.
    try:
        import pillow_heif  # type: ignore

        pillow_heif.register_heif_opener()
        formats.append("HEIF")
    except ImportError as exc:
        if path.suffix.lower() == ".heic":
            raise ExtractionError(
                "HEIC support requires pillow-heif. Reinstall the project "
                "to pick up the new dependency."
            ) from exc

    if not _tesseract_binary_available(pytesseract):
        raise ExtractionError(
            "tesseract binary not found on PATH. Install it (macOS: "
            "`brew install tesseract`) and re-run the upload."
        )

    try:
        with Image.open(path, formats=formats) as img:
            # Force-load and convert to a mode tesseract handles cleanly.
            # Some PNGs come in palette mode and produce odd OCR output
            # without normalization.
            normalized = img.convert("RGB")
            text = pytesseract.image_to_string(normalized)
    except Exception as exc:
        # pytesseract raises ``TesseractError`` with the binary's stderr;
        # PIL raises ``UnidentifiedImageError`` for files we can't read.
        # Both are user-facing extraction failures.
        raise ExtractionError(f"OCR failed: {exc}") from exc

    return (text or "").strip(), "ocr"


def _tesseract_binary_available(pytesseract) -> bool:
    """Best-effort probe — does ``tesseract --version`` succeed?

    pytesseract caches the binary path in ``pytesseract.tesseract_cmd``
    and falls back to ``shutil.which("tesseract")``. We invoke
    ``get_tesseract_version`` because it actually shells out — the
    cheaper check (``shutil.which``) misses cases where the path is
    stale or the binary is broken.
    """
    try:
        pytesseract.get_tesseract_version()
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Link
# ---------------------------------------------------------------------------


def extract_link(
    url: str,
    *,
    timeout_seconds: float = 10.0,
    user_agent: str = "MeetingMinutesTaker/1.0",
    max_response_bytes: int = 10 * 1024 * 1024,
) -> tuple[str, str, dict[str, str]]:
    """Fetch ``url`` and extract its readable text + a small metadata dict.

    Returns ``(text, "link-trafilatura", metadata)`` where ``metadata``
    carries ``page_title`` (and possibly ``og_image``) for the storage
    layer to record on the row. The caller — :func:`storage.add_link` —
    decides what to do with that metadata; we keep this function
    side-effect-free so it can also serve a future "refresh link"
    operation.

    Failure modes (timeout, 404, non-HTML body, response too large) all
    raise :class:`ExtractionError` with a one-line summary so the worker
    surfaces something the user can act on.

    The body is fetched with ``httpx`` (already a dep) and parsed by
    ``trafilatura``, which is purpose-built for readable-text extraction
    from web pages — strips chrome, ads, and navigation.
    """
    try:
        import httpx  # type: ignore
        import trafilatura  # type: ignore
    except ImportError as exc:
        raise ExtractionError(
            "httpx or trafilatura is not installed. Reinstall the project "
            "to pick up the new dependencies."
        ) from exc

    try:
        with httpx.Client(
            follow_redirects=True,
            timeout=timeout_seconds,
            headers={"User-Agent": user_agent},
        ) as client:
            response = client.get(url)
    except httpx.HTTPError as exc:
        raise ExtractionError(f"Could not fetch URL: {exc}") from exc

    if response.status_code >= 400:
        raise ExtractionError(
            f"Fetch returned HTTP {response.status_code} for {url}"
        )

    content_type = (response.headers.get("content-type") or "").split(";")[0].strip()
    if content_type and not content_type.startswith(("text/html", "application/xhtml")):
        raise ExtractionError(
            f"URL returned {content_type or 'unknown'} (expected HTML)"
        )

    if len(response.content) > max_response_bytes:
        raise ExtractionError(
            f"Response too large ({len(response.content)} bytes > "
            f"{max_response_bytes} cap)"
        )

    html = response.text
    extracted = trafilatura.extract(
        html,
        include_comments=False,
        include_tables=True,
        no_fallback=False,
    )
    if not extracted:
        # Fall back to a plain-text strip so the user at least gets the
        # raw page content for grounding. trafilatura is conservative
        # and can return None on pages it doesn't recognize as articles.
        extracted = _crude_html_to_text(html)

    metadata = _extract_link_metadata(html)
    return (extracted or "").strip(), "link-trafilatura", metadata


def _crude_html_to_text(html: str) -> str:
    """Last-resort HTML→text converter when trafilatura returns nothing.

    Strips tags via the stdlib ``html.parser``. Not pretty — the goal
    is to give the summarizer *something* to work with for pages where
    the article-detection heuristics fail (e.g. landing pages,
    internal wikis with non-standard markup).
    """
    from html.parser import HTMLParser

    class _Strip(HTMLParser):
        def __init__(self) -> None:
            super().__init__()
            self.parts: list[str] = []
            self._skip_depth = 0

        def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ANN001
            if tag in {"script", "style", "noscript"}:
                self._skip_depth += 1

        def handle_endtag(self, tag: str) -> None:
            if tag in {"script", "style", "noscript"} and self._skip_depth:
                self._skip_depth -= 1

        def handle_data(self, data: str) -> None:
            if self._skip_depth == 0:
                self.parts.append(data)

    p = _Strip()
    p.feed(html)
    return " ".join("".join(p.parts).split())


def _extract_link_metadata(html: str) -> dict[str, str]:
    """Pull out ``<title>`` and ``og:image`` for storage.

    Best-effort: regex-only so we don't drag in another HTML parser
    dependency. The title goes onto the attachment row when the user
    didn't supply one; ``og_image`` is recorded but unused until the
    thumbnail-rendering batch lands.
    """
    import re

    metadata: dict[str, str] = {}

    title_match = re.search(
        r"<title[^>]*>(.*?)</title>", html, re.IGNORECASE | re.DOTALL
    )
    if title_match:
        metadata["page_title"] = " ".join(title_match.group(1).split())

    og_match = re.search(
        r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
        html,
        re.IGNORECASE,
    )
    if og_match:
        metadata["og_image"] = og_match.group(1)

    return metadata
