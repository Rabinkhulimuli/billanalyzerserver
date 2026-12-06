"""Stage uploads on disk with streaming hash/size checks.

Local files and temporary Cloudinary uploads use random UUID names, never the
client-provided filename. A temporary ``.part`` suffix is used until the real
content type has been sniffed.
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from dataclasses import dataclass
from pathlib import Path

from fastapi import UploadFile

from app.core.exceptions import FileTooLargeError, UnsupportedFileError
from app.utils.files import canonical_extension

CHUNK_SIZE = 1024 * 1024
logger = logging.getLogger(__name__)


@dataclass(slots=True, frozen=True)
class SavedUpload:
    relative_path: str
    absolute_path: Path
    sha256: str
    size_bytes: int


def temp_relative_path(user_id: uuid.UUID) -> str:
    return f"{user_id}/{uuid.uuid4().hex}.part"


async def save_upload(
    upload: UploadFile,
    *,
    storage_root: Path,
    user_id: uuid.UUID,
    max_bytes: int,
) -> SavedUpload:
    """Stream an upload to disk, enforcing the size limit and hashing it."""
    relative_path = temp_relative_path(user_id)
    absolute_path = storage_root / Path(relative_path)
    absolute_path.parent.mkdir(parents=True, exist_ok=True)

    digest = hashlib.sha256()
    size = 0
    try:
        with absolute_path.open("wb") as handle:
            while True:
                chunk = await upload.read(CHUNK_SIZE)
                if not chunk:
                    break
                size += len(chunk)
                if size > max_bytes:
                    raise FileTooLargeError(
                        f"File exceeds the {max_bytes // (1024 * 1024)} MB limit"
                    )
                digest.update(chunk)
                handle.write(chunk)
        if size == 0:
            raise UnsupportedFileError("Empty file")
    except BaseException:
        delete_stored_file(storage_root, relative_path)
        raise

    return SavedUpload(
        relative_path=relative_path,
        absolute_path=absolute_path,
        sha256=digest.hexdigest(),
        size_bytes=size,
    )


def adopt_sniffed_extension(
    saved: SavedUpload, *, storage_root: Path, mime_type: str
) -> SavedUpload:
    """Rename the temporary file to its canonical extension."""
    extension = canonical_extension(mime_type)
    relative_path = saved.relative_path[: -len(".part")] + extension
    absolute_path = storage_root / Path(relative_path)
    saved.absolute_path.replace(absolute_path)
    return SavedUpload(
        relative_path=relative_path,
        absolute_path=absolute_path,
        sha256=saved.sha256,
        size_bytes=saved.size_bytes,
    )


def delete_stored_file(storage_root: Path, relative_path: str | None) -> None:
    if not relative_path:
        return
    try:
        (storage_root / Path(relative_path)).unlink(missing_ok=True)
    except OSError:
        logger.exception("Could not remove temporary stored file")
