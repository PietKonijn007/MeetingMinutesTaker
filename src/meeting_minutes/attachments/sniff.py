"""Tell what an uploaded file is from its content.

The type a browser sends with an upload and the file's name are both chosen
by the sender, so neither says what the bytes are. The extractors hand those
bytes to PDF, Office and image parsers; this decides which one from the
content itself, and refuses anything that is none of the supported types.
"""

from __future__ import annotations

import zipfile
from typing import BinaryIO

PDF = "application/pdf"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
PNG = "image/png"
JPEG = "image/jpeg"
HEIC = "image/heic"

# Major brands of HEIF still images and sequences (ISO/IEC 23008-12).
_HEIF_BRANDS = frozenset(
    {b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"hevm", b"hevs", b"mif1", b"msf1"}
)


def detect_mime(fileobj: BinaryIO) -> str | None:
    """The MIME type of ``fileobj`` judged by its content, or None if it is
    not a supported type. Leaves the position at the start of the file."""
    fileobj.seek(0)
    head = fileobj.read(1024)
    fileobj.seek(0)

    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return PNG
    if head.startswith(b"\xff\xd8\xff"):
        return JPEG
    if head[4:8] == b"ftyp" and head[8:12] in _HEIF_BRANDS:
        return HEIC
    if b"%PDF-" in head:  # the header may follow up to 1024 bytes of preamble
        return PDF
    if head.startswith(b"PK\x03\x04"):
        return _office_type(fileobj)
    return None


def _office_type(fileobj: BinaryIO) -> str | None:
    """DOCX and PPTX are both ZIP archives; the main part tells them apart."""
    try:
        with zipfile.ZipFile(fileobj) as archive:
            names = set(archive.namelist())
    except (zipfile.BadZipFile, OSError):
        return None
    finally:
        fileobj.seek(0)
    if "word/document.xml" in names:
        return DOCX
    if "ppt/presentation.xml" in names:
        return PPTX
    return None
