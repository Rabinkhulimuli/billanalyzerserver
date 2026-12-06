"""Batch upload endpoints and batch inspection."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_session
from app.core.enums import BatchItemStatus, BatchStatus, DateSystemHint, Direction
from app.core.exceptions import AppError, NotFoundError
from app.core.pagination import Pagination, pagination_params
from app.core.responses import success
from app.models import UploadBatch, UploadBatchItem, User
from app.schemas.uploads import (
    BatchDetailOut,
    BatchItemOut,
    BatchOut,
    UploadItemOut,
    UploadResultOut,
)
from app.services.uploads import IngestOutcome, batch_status_for, ingest_upload
from app.utils.files import safe_display_filename

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/uploads", tags=["uploads"])


def _failed_outcome(filename: str | None, code: str, message: str) -> IngestOutcome:
    return IngestOutcome(
        original_filename=safe_display_filename(filename or "upload"),
        status=BatchItemStatus.FAILED,
        error_code=code,
        error_message=message,
    )


def _upload_item(item: UploadBatchItem) -> UploadItemOut:
    return UploadItemOut(
        batch_item_id=item.id,
        original_filename=item.original_filename,
        status=item.status,
        document_id=item.document_id,
        duplicate_of_document_id=(
            item.document_id if item.status == BatchItemStatus.DUPLICATE else None
        ),
        sha256=item.sha256,
        size_bytes=item.size_bytes,
        error=item.error,
    )


@router.post(
    "",
    summary="Upload one or more documents",
    description=(
        "Accepts a mixed batch. Each file is validated, hashed and stored "
        "independently, so one bad file never fails the rest of the batch."
    ),
)
async def create_upload(
    request: Request,
    files: Annotated[list[UploadFile], File(description="Files to ingest")],
    hint_direction: Annotated[Direction | None, Form()] = None,
    hint_currency: Annotated[str | None, Form(max_length=3)] = None,
    hint_date: Annotated[date | None, Form()] = None,
    hint_date_system: Annotated[DateSystemHint | None, Form()] = None,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    settings = request.app.state.settings
    storage_root = request.app.state.storage_root

    if not files:
        raise AppError(
            "At least one file is required",
            code="validation_error",
            status_code=422,
        )
    if len(files) > settings.max_batch_files:
        raise AppError(
            f"A batch may contain at most {settings.max_batch_files} files",
            code="too_many_files",
            status_code=400,
        )

    batch = UploadBatch(
        user_id=user.id,
        status=BatchStatus.PROCESSING,
        file_count=len(files),
        hint_direction=hint_direction.value if hint_direction else None,
        hint_currency=hint_currency.upper() if hint_currency else None,
        hint_date=hint_date,
        hint_date_system=hint_date_system.value if hint_date_system else None,
    )
    session.add(batch)
    await session.flush()

    outcomes: list[IngestOutcome] = []
    items: list[UploadBatchItem] = []
    for upload in files:
        try:
            # A savepoint keeps an unexpected failure from poisoning the whole
            # batch, while still persisting files processed before/after it.
            async with session.begin_nested():
                outcome = await ingest_upload(
                    session=session,
                    settings=settings,
                    storage_root=storage_root,
                    user=user,
                    upload=upload,
                    job_max_attempts=settings.job_max_attempts,
                    batch_id=batch.id,
                )
        except AppError as exc:
            outcome = _failed_outcome(upload.filename, exc.code, exc.message)
        except Exception:  # noqa: BLE001 - recorded per file, batch continues
            logger.exception(
                "Unexpected upload failure", extra={"document_id": None, "job_id": None}
            )
            outcome = _failed_outcome(
                upload.filename,
                "internal_error",
                "Unexpected error while ingesting this file",
            )

        outcomes.append(outcome)
        item = UploadBatchItem(
            batch_id=batch.id,
            user_id=user.id,
            original_filename=outcome.original_filename,
            stored_path=outcome.stored_path,
            sha256=outcome.sha256,
            size_bytes=outcome.size_bytes,
            document_id=outcome.document_id,
            status=outcome.status,
            error=outcome.error_message,
            finished_at=datetime.now(UTC),
        )
        session.add(item)
        items.append(item)

    await session.flush()
    batch.status = batch_status_for([outcome.status for outcome in outcomes])
    batch.finished_at = datetime.now(UTC)
    await session.commit()

    await session.refresh(batch)
    for item in items:
        await session.refresh(item)

    result = UploadResultOut(
        batch_id=batch.id,
        status=batch.status,
        file_count=batch.file_count,
        created_at=batch.created_at,
        finished_at=batch.finished_at,
        items=[_upload_item(item) for item in items],
    )
    return success(result)


@router.get("/batches", summary="List upload batches")
async def list_batches(
    pagination: Pagination = Depends(pagination_params),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    conditions = [UploadBatch.user_id == user.id]
    total = await session.scalar(select(func.count()).select_from(UploadBatch).where(*conditions))
    rows = (
        await session.scalars(
            select(UploadBatch)
            .where(*conditions)
            .order_by(UploadBatch.created_at.desc(), UploadBatch.id)
            .offset(pagination.offset)
            .limit(pagination.page_size)
        )
    ).all()
    data = [BatchOut.model_validate(row) for row in rows]
    return success(data, pagination.meta(total or 0))


@router.get("/batches/{batch_id}", summary="Get an upload batch with its files")
async def get_batch(
    batch_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    batch = await session.get(UploadBatch, batch_id)
    if batch is None or batch.user_id != user.id:
        raise NotFoundError("Upload batch not found")

    items = (
        await session.scalars(
            select(UploadBatchItem)
            .where(UploadBatchItem.batch_id == batch.id)
            .order_by(UploadBatchItem.created_at, UploadBatchItem.id)
        )
    ).all()

    base = BatchOut.model_validate(batch)
    detail = BatchDetailOut(
        **base.model_dump(),
        items=[BatchItemOut.model_validate(item) for item in items],
    )
    return success(detail)
