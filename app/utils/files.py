"""Filename and storage path helpers.

All paths are built with pathlib and stored relative to the configured storage
root so the same database works on Windows and inside Docker.
"""

from __future__ import annotations

import re
import unicodedata
import uuid
from pathlib import Path

from app.core.enums import ExtractionKind

_SAFE_CHARS = re.compile(r"[^A-Za-z0-9._ ()\-\u0900-\u097F]+")

EXTENSION_BY_MIME: dict[str, str] = {
    "application/pdf": ".pdf",
    "text/csv": ".csv",
    "application/vnd.ms-excel": ".xls",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/tiff": ".tif",
    "image/webp": ".webp",
    "image/bmp": ".bmp",
}

KIND_BY_MIME: dict[str, ExtractionKind] = {
    "application/pdf": ExtractionKind.PDF,
    "text/csv": ExtractionKind.CSV,
    "application/vnd.ms-excel": ExtractionKind.EXCEL,
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ExtractionKind.EXCEL,
    "image/jpeg": ExtractionKind.IMAGE,
    "image/png": ExtractionKind.IMAGE,
    "image/tiff": ExtractionKind.IMAGE,
    "image/webp": ExtractionKind.IMAGE,
    "image/bmp": ExtractionKind.IMAGE,
}

_COMPATIBLE_EXTENSIONS: dict[str, set[str]] = {
    "application/pdf": {".pdf"},
    "text/csv": {".csv"},
    "application/vnd.ms-excel": {".xls"},
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": {".xlsx"},
    "image/jpeg": {".jpg", ".jpeg"},
    "image/png": {".png"},
    "image/tiff": {".tif", ".tiff"},
    "image/webp": {".webp"},
    "image/bmp": {".bmp"},
}


def safe_display_filename(filename: str) -> str:
    """Sanitise an uploaded filename for storage in the DB only.

    The filename is never used as the on-disk path.
    """
    base = Path(filename or "upload").name
    normalised = unicodedata.normalize("NFKC", base)
    cleaned = _SAFE_CHARS.sub("_", normalised).strip(" ._")
    if not cleaned:
        cleaned = "upload"
    return cleaned[:200]


def extension_of(filename: str) -> str:
    return Path(filename).suffix.lower()


def is_extension_compatible(mime_type: str, extension: str) -> bool:
    allowed = _COMPATIBLE_EXTENSIONS.get(mime_type)
    return bool(allowed and extension.lower() in allowed)


def canonical_extension(mime_type: str) -> str:
    return EXTENSION_BY_MIME[mime_type]


def extraction_kind(mime_type: str) -> ExtractionKind:
    return KIND_BY_MIME[mime_type]


def relative_document_path(user_id: uuid.UUID, mime_type: str) -> str:
    """Return ``<user_id>/<uuid><canonical_ext>`` using POSIX separators."""
    return f"{user_id}/{uuid.uuid4().hex}{canonical_extension(mime_type)}"


def resolve_storage_path(storage_root: Path, stored_path: str) -> Path:
    """Resolve a stored relative path defensively (no traversal)."""
    relative = Path(stored_path)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("invalid stored path")
    resolved = (storage_root / relative).resolve()
    root = storage_root.resolve()
    if root not in resolved.parents and resolved != root:
        raise ValueError("stored path escapes storage root")
    return resolved
