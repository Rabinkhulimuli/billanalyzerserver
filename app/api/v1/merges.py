"""Merge suggestion review, manual merges and undo endpoints."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_session
from app.core.enums import MergeKind, MergeSuggestionStatus
from app.core.exceptions import NotFoundError
from app.core.pagination import Pagination, pagination_params
from app.core.responses import success
from app.models import MergeOperation, MergeSuggestion, User
from app.schemas.merges import (
    BulkMergeOut,
    DismissedSuggestionOut,
    ManualMergeIn,
    MergeApplyIn,
    MergeBulkApplyIn,
    MergeOperationOut,
    MergePreviewOut,
    MergeSuggestionOut,
    PreviewDocumentOut,
    PreviewItemOut,
    PreviewTransactionOut,
)
from app.services.merging import (
    apply_suggestion,
    bulk_apply,
    dismiss_suggestion,
    manual_merge,
    preview_suggestion,
    undo_operation,
)

router = APIRouter(tags=["merges"])

_PREVIEW_MODEL: dict[str, type[BaseModel]] = {
    MergeKind.TRANSACTION.value: PreviewTransactionOut,
    MergeKind.ITEM.value: PreviewItemOut,
    MergeKind.DOCUMENT.value: PreviewDocumentOut,
}


def _preview_dict(kind: str, value: object | None) -> dict[str, Any] | None:
    if value is None:
        return None
    model = _PREVIEW_MODEL.get(kind)
    if model is None:
        return None
    return model.model_validate(value, from_attributes=True).model_dump(mode="json")


def _suggestion_out(suggestion: MergeSuggestion) -> MergeSuggestionOut:
    return MergeSuggestionOut.model_validate(suggestion)


@router.get("/merge-suggestions", summary="List merge suggestions")
async def list_suggestions(
    kind: MergeKind | None = Query(None, description="Filter by merge kind"),
    status: MergeSuggestionStatus | None = Query(None, description="Filter by status"),
    pagination: Pagination = Depends(pagination_params),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    conditions = [MergeSuggestion.user_id == user.id]
    if kind is not None:
        conditions.append(MergeSuggestion.kind == kind)
    if status is not None:
        conditions.append(MergeSuggestion.status == status)

    total = await session.scalar(
        select(func.count()).select_from(MergeSuggestion).where(*conditions)
    )
    rows = (
        await session.scalars(
            select(MergeSuggestion)
            .where(*conditions)
            .order_by(MergeSuggestion.created_at.desc(), MergeSuggestion.id)
            .offset(pagination.offset)
            .limit(pagination.page_size)
        )
    ).all()
    return success([_suggestion_out(row) for row in rows], pagination.meta(total or 0))


@router.get("/merge-suggestions/{suggestion_id}", summary="Get a merge suggestion")
async def get_suggestion(
    suggestion_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    suggestion = await session.get(MergeSuggestion, suggestion_id)
    if suggestion is None or suggestion.user_id != user.id:
        raise NotFoundError("Merge suggestion not found")
    return success(_suggestion_out(suggestion))


@router.get(
    "/merge-suggestions/{suggestion_id}/preview",
    summary="Preview a merge suggestion",
    description=(
        "Shows the proposed primary row, every member and any conflicting "
        "fields before the user commits the merge."
    ),
)
async def preview(
    suggestion_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    payload = await preview_suggestion(session, user, suggestion_id)
    suggestion: MergeSuggestion = payload["suggestion"]
    kind = suggestion.kind
    return success(
        MergePreviewOut(
            suggestion=_suggestion_out(suggestion),
            kind=kind,
            primary=_preview_dict(kind, payload.get("primary")),
            members=[
                preview
                for preview in (
                    _preview_dict(kind, member) for member in payload.get("members", [])
                )
                if preview is not None
            ],
            conflicts=payload.get("conflicts", {}),
        )
    )


@router.post("/merge-suggestions/{suggestion_id}/apply", summary="Apply a merge suggestion")
async def apply(
    suggestion_id: uuid.UUID,
    payload: MergeApplyIn | None = None,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    operation = await apply_suggestion(
        session,
        user,
        suggestion_id,
        field_overrides=payload.field_overrides if payload else None,
        combine_quantities=payload.combine_quantities if payload else False,
    )
    return success(MergeOperationOut.model_validate(operation))


@router.post("/merge-suggestions/{suggestion_id}/dismiss", summary="Dismiss a merge suggestion")
async def dismiss(
    suggestion_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    suggestion = await dismiss_suggestion(session, user, suggestion_id)
    return success(
        DismissedSuggestionOut(
            id=suggestion.id,
            status=suggestion.status,
            resolved_at=suggestion.resolved_at,
        )
    )


@router.post(
    "/merge-suggestions/bulk-apply",
    summary="Apply several merge suggestions atomically",
    description="Either every suggestion applies or the transaction rolls back.",
)
async def bulk(
    payload: MergeBulkApplyIn,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    operations = await bulk_apply(
        session,
        user,
        payload.suggestion_ids,
        field_overrides=payload.field_overrides,
        combine_quantities=payload.combine_quantities,
    )
    return success(
        BulkMergeOut(
            applied=len(operations),
            operations=[MergeOperationOut.model_validate(operation) for operation in operations],
        )
    )


@router.post("/merges", summary="Manually merge transactions, items or documents")
async def create_merge(
    payload: ManualMergeIn,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    operation = await manual_merge(
        session,
        user,
        kind=payload.kind.value,
        primary_id=payload.primary_id,
        member_ids=payload.member_ids,
        field_overrides=payload.field_overrides,
        combine_quantities=payload.combine_quantities,
    )
    return success(MergeOperationOut.model_validate(operation))


@router.get("/merge-operations", summary="List applied merge operations")
async def list_operations(
    kind: MergeKind | None = Query(None, description="Filter by merge kind"),
    include_undone: bool = Query(True, description="Include operations that were undone"),
    pagination: Pagination = Depends(pagination_params),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    conditions = [MergeOperation.user_id == user.id]
    if kind is not None:
        conditions.append(MergeOperation.kind == kind)
    if not include_undone:
        conditions.append(MergeOperation.undone_at.is_(None))

    total = await session.scalar(
        select(func.count()).select_from(MergeOperation).where(*conditions)
    )
    rows = (
        await session.scalars(
            select(MergeOperation)
            .where(*conditions)
            .order_by(MergeOperation.applied_at.desc(), MergeOperation.id)
            .offset(pagination.offset)
            .limit(pagination.page_size)
        )
    ).all()
    data = [MergeOperationOut.model_validate(row) for row in rows]
    return success(data, pagination.meta(total or 0))


@router.get("/merge-operations/{operation_id}", summary="Get one merge operation")
async def get_operation(
    operation_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    operation = await session.get(MergeOperation, operation_id)
    if operation is None or operation.user_id != user.id:
        raise NotFoundError("Merge operation not found")
    return success(MergeOperationOut.model_validate(operation))


@router.post("/merge-operations/{operation_id}/undo", summary="Undo an applied merge")
async def undo(
    operation_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    operation = await undo_operation(session, user, operation_id)
    return success(MergeOperationOut.model_validate(operation))
