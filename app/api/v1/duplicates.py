"""Duplicate candidate review endpoints."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_session
from app.core.enums import CandidateStatus, DuplicateKind
from app.core.exceptions import NotFoundError
from app.core.pagination import Pagination, pagination_params
from app.core.responses import success
from app.dedupe.fingerprint import parse_ref
from app.models import DuplicateCandidate, User
from app.schemas.dedupe import (
    DuplicateCandidateOut,
    DuplicateReviewIn,
    DuplicateScanOut,
)
from app.services.dedupe import scan_and_suggest
from app.services.merging import auto_apply_exact_transactions, review_candidate

router = APIRouter(prefix="/duplicates", tags=["duplicates"])


def _ref_uuid(ref: str) -> uuid.UUID | None:
    prefix, value = parse_ref(ref)
    if prefix not in {"doc", "txn", "upload"}:
        return None
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


def _candidate_out(candidate: DuplicateCandidate) -> DuplicateCandidateOut:
    return DuplicateCandidateOut(
        id=candidate.id,
        kind=candidate.kind,
        primary_ref=candidate.primary_ref,
        duplicate_ref=candidate.duplicate_ref,
        primary_id=_ref_uuid(candidate.primary_ref),
        duplicate_id=_ref_uuid(candidate.duplicate_ref),
        score=candidate.score,
        status=candidate.status,
        details=candidate.details or {},
        created_at=candidate.created_at,
        resolved_at=candidate.resolved_at,
    )


@router.post(
    "/scan",
    summary="Scan for duplicates and generate merge suggestions",
    description=(
        "Runs the duplicate detector over current transactions and document "
        "perceptual hashes, then turns new clusters into actionable merge "
        "suggestions. Dismissed pairs never reappear."
    ),
)
async def scan_duplicates(
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    settings = request.app.state.settings
    result = await scan_and_suggest(session, user, settings)
    auto_merged = await auto_apply_exact_transactions(session, user)
    return success(
        DuplicateScanOut(
            document_candidates=result.document_candidates,
            row_exact=result.row_exact,
            row_fuzzy=result.row_fuzzy,
            suggestions=result.suggestions,
            auto_merged=auto_merged,
        )
    )


@router.get("", summary="List duplicate candidates")
async def list_duplicates(
    kind: DuplicateKind | None = Query(None, description="Filter by duplicate kind"),
    status: CandidateStatus | None = Query(None, description="Filter by review status"),
    pagination: Pagination = Depends(pagination_params),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    conditions = [DuplicateCandidate.user_id == user.id]
    if kind is not None:
        conditions.append(DuplicateCandidate.kind == kind)
    if status is not None:
        conditions.append(DuplicateCandidate.status == status)

    total = await session.scalar(
        select(func.count()).select_from(DuplicateCandidate).where(*conditions)
    )
    rows = (
        await session.scalars(
            select(DuplicateCandidate)
            .where(*conditions)
            .order_by(DuplicateCandidate.created_at.desc(), DuplicateCandidate.id)
            .offset(pagination.offset)
            .limit(pagination.page_size)
        )
    ).all()
    return success([_candidate_out(row) for row in rows], pagination.meta(total or 0))


@router.get("/{candidate_id}", summary="Get one duplicate candidate")
async def get_duplicate(
    candidate_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    candidate = await session.get(DuplicateCandidate, candidate_id)
    if candidate is None or candidate.user_id != user.id:
        raise NotFoundError("Duplicate candidate not found")
    return success(_candidate_out(candidate))


@router.patch("/{candidate_id}", summary="Confirm or reject a duplicate candidate")
async def review_duplicate(
    candidate_id: uuid.UUID,
    payload: DuplicateReviewIn,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    candidate = await review_candidate(
        session, user, candidate_id, confirm=payload.status == "confirmed"
    )
    return success(_candidate_out(candidate))
