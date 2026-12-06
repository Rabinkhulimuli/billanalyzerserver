"""Upload ingestion: validate, store, sniff, deduplicate and enqueue processing."""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass
from pathlib import Path

from fastapi import UploadFile
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.enums import BatchItemStatus, BatchStatus, DocumentStatus, JobType, StorageProvider
from app.core.exceptions import UnsupportedFileError
from app.models import Document, User
from app.services import jobs
from app.services.cloudinary_storage import delete_asset, upload_asset
from app.services.storage import (
    adopt_sniffed_extension,
    delete_stored_file,
    save_upload,
)
from app.utils.files import extension_of, safe_display_filename
from app.utils.mime import detect_mime

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class IngestOutcome:
    original_filename: str
    status: BatchItemStatus
    stored_path: str | None = None
    sha256: str | None = None
    size_bytes: int | None = None
    document_id: uuid.UUID | None = None
    error_code: str | None = None
    error_message: str | None = None


def _validate_filename(settings: Settings, filename: str) -> str:
    extension = extension_of(filename)
    if not extension:
        raise UnsupportedFileError("File has no extension")
    if extension not in settings.allowed_extensions:
        allowed = ", ".join(settings.allowed_extensions)
        raise UnsupportedFileError(f"Extension '{extension}' is not allowed (allowed: {allowed})")
    return extension


async def ingest_upload(
    *,
    session: AsyncSession,
    settings: Settings,
    storage_root: Path,
    user: User,
    upload: UploadFile,
    job_max_attempts: int,
    batch_id: uuid.UUID | None = None,
) -> IngestOutcome:
    """Ingest one file. Raises ``AppError`` for expected per-file failures."""
    display_name = safe_display_filename(upload.filename or "upload")
    extension = _validate_filename(settings, display_name)

    saved = await save_upload(
        upload,
        storage_root=storage_root,
        user_id=user.id,
        max_bytes=settings.max_upload_bytes,
    )

    try:
        sniffed = detect_mime(saved.absolute_path, extension)
        stored = adopt_sniffed_extension(
            saved, storage_root=storage_root, mime_type=sniffed.mime_type
        )
    except Exception:
        delete_stored_file(storage_root, saved.relative_path)
        raise

    existing = await session.scalar(
        select(Document).where(
            Document.user_id == user.id,
            Document.sha256 == stored.sha256,
            Document.deleted_at.is_(None),
        )
    )
    if existing is not None:
        delete_stored_file(storage_root, stored.relative_path)
        return IngestOutcome(
            original_filename=display_name,
            status=BatchItemStatus.DUPLICATE,
            sha256=stored.sha256,
            size_bytes=stored.size_bytes,
            document_id=existing.id,
        )

    cloudinary_asset: tuple[str, str, str | None] | None = None
    storage_provider = StorageProvider(settings.storage_backend)
    if storage_provider is StorageProvider.CLOUDINARY:
        try:
            cloudinary_asset = await asyncio.to_thread(
                upload_asset,
                stored.absolute_path,
                settings=settings,
                user_id=user.id,
                mime_type=sniffed.mime_type,
            )
        finally:
            delete_stored_file(storage_root, stored.relative_path)

    try:
        document = Document(
            user_id=user.id,
            batch_id=batch_id,
            original_filename=display_name,
            stored_path=stored.relative_path if cloudinary_asset is None else None,
            storage_provider=storage_provider,
            cloudinary_public_id=cloudinary_asset[0] if cloudinary_asset else None,
            cloudinary_resource_type=cloudinary_asset[1] if cloudinary_asset else None,
            cloudinary_format=cloudinary_asset[2] if cloudinary_asset else None,
            mime_type=sniffed.mime_type,
            size_bytes=stored.size_bytes,
            sha256=stored.sha256,
            status=DocumentStatus.UPLOADED,
        )
        session.add(document)
        await session.flush()

        jobs.enqueue(
            session,
            user_id=user.id,
            job_type=JobType.PROCESS_DOCUMENT,
            document_id=document.id,
            max_attempts=job_max_attempts,
        )
        await session.flush()
    except Exception:
        if cloudinary_asset is not None:
            try:
                await asyncio.to_thread(
                    delete_asset,
                    settings=settings,
                    public_id=cloudinary_asset[0],
                    resource_type=cloudinary_asset[1],
                )
            except Exception:
                logger.exception("Could not clean up uncommitted Cloudinary upload")
        raise
    finally:
        if cloudinary_asset is not None:
            delete_stored_file(storage_root, stored.relative_path)

    logger.info("Upload stored", extra={"document_id": str(document.id)})
    return IngestOutcome(
        original_filename=display_name,
        status=BatchItemStatus.DONE,
        stored_path=stored.relative_path if cloudinary_asset is None else None,
        sha256=stored.sha256,
        size_bytes=stored.size_bytes,
        document_id=document.id,
    )


def batch_status_for(statuses: list[BatchItemStatus]) -> str:
    failures = sum(1 for status in statuses if status is BatchItemStatus.FAILED)
    if failures == 0:
        return BatchStatus.DONE
    if failures == len(statuses):
        return BatchStatus.FAILED
    return BatchStatus.PARTIAL


__all__ = ["IngestOutcome", "batch_status_for", "ingest_upload"]
