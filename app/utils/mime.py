"""Content sniffing and structural validation for uploads."""

from __future__ import annotations

import zipfile
from dataclasses import dataclass
from pathlib import Path

import filetype
from PIL import Image, UnidentifiedImageError

from app.core.enums import ExtractionKind
from app.core.exceptions import UnsupportedFileError
from app.utils.files import (
    EXTENSION_BY_MIME,
    canonical_extension,
    extraction_kind,
    is_extension_compatible,
)

PDF_MAGIC = b"%PDF"
ZIP_MAGIC = b"PK\x03\x04"
OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

_IMAGE_MIME_BY_FORMAT = {
    "JPEG": "image/jpeg",
    "PNG": "image/png",
    "TIFF": "image/tiff",
    "WEBP": "image/webp",
    "BMP": "image/bmp",
}


@dataclass(slots=True, frozen=True)
class SniffResult:
    mime_type: str
    extension: str
    kind: ExtractionKind


def _is_probably_text(head: bytes) -> bool:
    if b"\x00" in head:
        return False
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            head.decode(encoding)
            return True
        except UnicodeDecodeError:
            continue
    return False


def _detect_pdf_or_office(path: Path, head: bytes) -> str | None:
    if head.startswith(PDF_MAGIC):
        return "application/pdf"
    if head.startswith(OLE_MAGIC):
        return "application/vnd.ms-excel"
    if head.startswith(ZIP_MAGIC):
        try:
            with zipfile.ZipFile(path) as archive:
                names = set(archive.namelist())
        except zipfile.BadZipFile as exc:
            raise UnsupportedFileError("Corrupt ZIP/XLSX container") from exc
        if "xl/workbook.xml" in names:
            return "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        raise UnsupportedFileError("ZIP archive is not an Excel workbook")
    return None


def _detect_image(path: Path) -> str | None:
    try:
        with Image.open(path) as image:
            image.verify()
        with Image.open(path) as image:
            return _IMAGE_MIME_BY_FORMAT.get((image.format or "").upper())
    except (UnidentifiedImageError, OSError):
        return None


def detect_mime(path: Path, claimed_extension: str) -> SniffResult:
    """Sniff real content and require it to match the claimed extension.

    Raises:
        UnsupportedFileError: for unknown/corrupt content or extension mismatch.
    """
    head = path.read_bytes()[:8192]
    if not head:
        raise UnsupportedFileError("Empty file")

    mime_type = _detect_pdf_or_office(path, head)

    if mime_type is None:
        guessed = filetype.guess(path)
        if guessed is not None:
            mime_type = guessed.mime
        elif _is_probably_text(head) and claimed_extension == ".csv":
            mime_type = "text/csv"

    if mime_type is None or mime_type not in EXTENSION_BY_MIME:
        # Fall back to a verified image check before rejecting.
        mime_type = _detect_image(path)

    if mime_type is None:
        raise UnsupportedFileError(f"Could not determine a supported file type for '{path.name}'")

    if mime_type.startswith("image/") and _detect_image(path) is None:
        raise UnsupportedFileError("Image file is corrupt or unreadable")

    if not is_extension_compatible(mime_type, claimed_extension):
        raise UnsupportedFileError(
            f"File content ({mime_type}) does not match extension '{claimed_extension}'"
        )

    return SniffResult(
        mime_type=mime_type,
        extension=canonical_extension(mime_type),
        kind=extraction_kind(mime_type),
    )
