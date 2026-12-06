"""Monthly, yearly, item and ledger report endpoints."""

from __future__ import annotations

from calendar import monthrange
from dataclasses import dataclass
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_session
from app.core.enums import Direction
from app.core.exceptions import AppError
from app.core.pagination import Pagination, pagination_params
from app.core.responses import success
from app.models import User
from app.services.reports import (
    item_report,
    ledger_report,
    monthly_report,
    upload_report,
    yearly_report,
)

router = APIRouter(prefix="/reports", tags=["reports"])


@dataclass(slots=True)
class ReportFilters:
    date_from: date | None
    date_to: date | None
    currency: str | None
    direction: Direction | None
    include_duplicates: bool
    include_merged: bool


def report_filters(
    date_from: date | None = Query(None, description="First transaction date (AD)"),
    date_to: date | None = Query(None, description="Last transaction date (AD)"),
    currency: str | None = Query(None, min_length=3, max_length=3),
    direction: Direction | None = Query(None, description="Filter by direction"),
    include_duplicates: bool = Query(
        False, description="Include suspected/confirmed duplicate rows"
    ),
    include_merged: bool = Query(False, description="Include merged rows"),
) -> ReportFilters:
    if date_from is not None and date_to is not None and date_from > date_to:
        raise AppError(
            "date_from must be on or before date_to",
            code="validation_error",
            status_code=422,
        )
    return ReportFilters(
        date_from=date_from,
        date_to=date_to,
        currency=currency,
        direction=direction,
        include_duplicates=include_duplicates,
        include_merged=include_merged,
    )


@router.get(
    "/monthly",
    summary="Monthly totals",
    description=(
        "Aggregates line-item amount, debit, credit and net totals per calendar month in SQL, "
        "and returns totals across the selected date range grouped by currency. "
        "Use debit_total for expenditure; rows are chronological and separated by currency. "
        "When a transaction has no extracted or inferred date, its document upload date is used "
        "for report grouping. "
        "Suspected duplicates, merged rows and soft-deleted documents are "
        "excluded by default; undated rows are returned separately."
    ),
)
async def monthly(
    year: int | None = Query(None, ge=1900, le=2200),
    filters: ReportFilters = Depends(report_filters),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    report = await monthly_report(
        session,
        user.id,
        year=year,
        date_from=filters.date_from,
        date_to=filters.date_to,
        currency=filters.currency,
        direction=filters.direction,
        include_duplicates=filters.include_duplicates,
        include_merged=filters.include_merged,
    )
    return success(report.model_dump(mode="json"))


@router.get(
    "/yearly",
    summary="Yearly totals",
    description=(
        "Same rules as the monthly report, grouped by calendar year. "
        "Use debit_total for expenditure; rows are chronological and separated by currency."
    ),
)
async def yearly(
    year: int | None = Query(None, ge=1900, le=2200),
    filters: ReportFilters = Depends(report_filters),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    report = await yearly_report(
        session,
        user.id,
        year=year,
        date_from=filters.date_from,
        date_to=filters.date_to,
        currency=filters.currency,
        direction=filters.direction,
        include_duplicates=filters.include_duplicates,
        include_merged=filters.include_merged,
    )
    return success(report.model_dump(mode="json"))


@router.get(
    "/items",
    summary="Item totals",
    description=(
        "Ranks item expenditure by debit_total, with transaction count and quantity totals. "
        "Use limit to return the top or least-spent items; the limit applies within each "
        "currency unless display_currency is selected. currency filters source transactions, "
        "while display_currency converts totals using historical Frankfurter rates. "
        "Use year and optional month for calendar-period filtering, or date_from/date_to."
    ),
)
async def items(
    year: int | None = Query(None, ge=1900, le=2200),
    month: int | None = Query(None, ge=1, le=12),
    limit: int | None = Query(None, ge=1, le=100),
    ranking: Literal["most_spent", "least_spent"] = Query("most_spent"),
    display_currency: str | None = Query(
        None, min_length=3, max_length=3, pattern=r"^[A-Za-z]{3}$"
    ),
    filters: ReportFilters = Depends(report_filters),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    if month is not None and year is None:
        raise AppError(
            "month requires year",
            code="validation_error",
            status_code=422,
        )
    if year is not None and (filters.date_from is not None or filters.date_to is not None):
        raise AppError(
            "year/month cannot be combined with date_from or date_to",
            code="validation_error",
            status_code=422,
        )
    date_from = filters.date_from
    date_to = filters.date_to
    if year is not None:
        selected_month = month or 1
        date_from = date(year, selected_month, 1)
        last_day = monthrange(year, selected_month)[1]
        date_to = date(year, selected_month, last_day)

    report = await item_report(
        session,
        user.id,
        date_from=date_from,
        date_to=date_to,
        currency=filters.currency,
        direction=filters.direction,
        include_duplicates=filters.include_duplicates,
        include_merged=filters.include_merged,
        limit=limit,
        ranking=ranking,
        display_currency=display_currency,
    )
    return success(report.model_dump(mode="json"))


@router.get(
    "/ledger",
    summary="Chronological ledger with running balance",
    description=(
        "Rows are ordered by date and line. The running balance is computed in "
        "SQL as credit minus debit, so bought/debit rows reduce it and "
        "sold/credit rows increase it."
    ),
)
async def ledger(
    filters: ReportFilters = Depends(report_filters),
    pagination: Pagination = Depends(pagination_params),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    report, total = await ledger_report(
        session,
        user.id,
        date_from=filters.date_from,
        date_to=filters.date_to,
        currency=filters.currency,
        direction=filters.direction,
        include_duplicates=filters.include_duplicates,
        include_merged=filters.include_merged,
        offset=pagination.offset,
        limit=pagination.page_size,
    )
    return success(report.model_dump(mode="json"), pagination.meta(total))


@router.get(
    "/uploads",
    summary="Upload batches with per-document item rows and totals",
    description=(
        "Groups each uploaded file under its batch, then reports extracted "
        "transaction item rows and totals by currency. Exact duplicate uploads "
        "are shown but are not counted twice in batch totals."
    ),
)
async def uploads(
    pagination: Pagination = Depends(pagination_params),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    report, total = await upload_report(
        session,
        user.id,
        offset=pagination.offset,
        limit=pagination.page_size,
    )
    return success(report.model_dump(mode="json"), pagination.meta(total))
