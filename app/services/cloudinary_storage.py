"""Authenticated Cloudinary storage for uploaded source files."""

from __future__ import annotations

import hashlib
import logging
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import cloudinary
from cloudinary import uploader, utils
from cloudinary.exceptions import Error as CloudinaryError

from app.core.config import Settings
from app.core.exceptions import CloudinaryStorageError
from app.utils.files import canonical_extension

logger = logging.getLogger(__name__)


def _configure(settings: Settings) -> None:
    if settings.cloudinary_url is None or not settings.cloudinary_url.get_secret_value():
        raise CloudinaryStorageError(
            "Cloudinary storage is enabled but CLOUDINARY_URL is not configured."
        )
    parsed_url = urlparse(settings.cloudinary_url.get_secret_value())
    if (
        parsed_url.scheme != "cloudinary"
        or not parsed_url.hostname
        or not parsed_url.username
        or not parsed_url.password
    ):
        raise CloudinaryStorageError(
            "CLOUDINARY_URL must use the format cloudinary://api_key:api_secret@cloud_name."
        )
    cloudinary.config(
        cloud_name=parsed_url.hostname,
        api_key=unquote(parsed_url.username),
        api_secret=unquote(parsed_url.password),
        secure=True,
    )


def upload_asset(
    path: Path,
    *,
    settings: Settings,
    user_id: uuid.UUID,
    mime_type: str,
) -> tuple[str, str, str | None]:
    """Upload a private source and return its public ID, resource type and format."""
    _configure(settings)
    resource_type = (
        "image" if mime_type.startswith("image/") or mime_type == "application/pdf" else "raw"
    )
    public_id = f"{settings.cloudinary_folder}/{user_id}/{uuid.uuid4().hex}"
    if resource_type == "raw":
        public_id += canonical_extension(mime_type)

    try:
        result: dict[str, Any] = uploader.upload(
            str(path),
            public_id=public_id,
            resource_type=resource_type,
            type="authenticated",
            asset_folder=settings.cloudinary_folder,
            overwrite=False,
            unique_filename=False,
        )
    except CloudinaryError as exc:
        raise CloudinaryStorageError("Cloudinary could not store the uploaded file.") from exc

    returned_public_id = result.get("public_id")
    returned_resource_type = result.get("resource_type")
    if not isinstance(returned_public_id, str) or returned_resource_type != resource_type:
        raise CloudinaryStorageError("Cloudinary returned incomplete asset information.")
    file_format = result.get("format")
    if resource_type == "image" and not isinstance(file_format, str):
        raise CloudinaryStorageError("Cloudinary returned no format for the uploaded image.")
    return (
        returned_public_id,
        returned_resource_type,
        file_format if isinstance(file_format, str) else None,
    )


def delete_asset(
    *,
    settings: Settings,
    public_id: str,
    resource_type: str,
) -> None:
    """Delete an uploaded asset that could not be committed to the database."""
    _configure(settings)
    try:
        result = uploader.destroy(
            public_id,
            resource_type=resource_type,
            type="authenticated",
            invalidate=True,
        )
    except CloudinaryError as exc:
        raise CloudinaryStorageError("Cloudinary could not remove an uncommitted asset.") from exc
    if result.get("result") != "ok":
        raise CloudinaryStorageError("Cloudinary did not confirm removal of an uncommitted asset.")


def download_asset(
    *,
    settings: Settings,
    public_id: str,
    resource_type: str,
    file_format: str | None,
    mime_type: str,
    expected_size: int,
    expected_sha256: str,
) -> Path:
    """Download an authenticated asset to a verified, short-lived temp file."""
    _configure(settings)
    suffix = f".{file_format}" if file_format else canonical_extension(mime_type)
    path: Path | None = None
    verified = False
    try:
        url = utils.private_download_url(
            public_id,
            file_format if resource_type == "image" else None,
            resource_type=resource_type,
            type="authenticated",
            expires_at=int(time.time()) + 300,
        )
        with tempfile.NamedTemporaryFile(
            prefix="appanalytics-", suffix=suffix, delete=False
        ) as output:
            path = Path(output.name)
            digest = hashlib.sha256()
            size = 0
            with urllib.request.urlopen(url, timeout=30) as response:
                while chunk := response.read(1024 * 1024):
                    size += len(chunk)
                    if size > expected_size:
                        raise CloudinaryStorageError(
                            "Downloaded Cloudinary file exceeds its recorded size."
                        )
                    digest.update(chunk)
                    output.write(chunk)
        if size != expected_size or digest.hexdigest() != expected_sha256:
            raise CloudinaryStorageError(
                "Downloaded Cloudinary file failed its size or checksum verification."
            )
        verified = True
        return path
    except CloudinaryStorageError:
        raise
    except (CloudinaryError, OSError, urllib.error.URLError, ValueError) as exc:
        raise CloudinaryStorageError("Could not retrieve the source file from Cloudinary.") from exc
    finally:
        if path is not None and not verified:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                logger.exception("Could not remove invalid temporary Cloudinary download")
