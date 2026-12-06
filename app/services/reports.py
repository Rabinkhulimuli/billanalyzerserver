"""SQL aggregation for monthly, yearly, item and ledger reports.

Every report excludes duplicate/merged rows and soft-deleted rows/documents by
default, keeps undated rows in a separate bucket, and aggregates with
``date_trunc``/``GROUP BY`` in PostgreSQL rather than Python loops.
"""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import Date, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import Direction, DupStatus, TxnStatus
from app.models import Document, Item, Transaction, UploadBatch, UploadBatchItem
from app.normalizers.dates import ad_to_bs_string
from app.normalizers.money import quantize_money
from app.schemas.reports import (
    CurrencyTotalsOut,
    ItemReportOut,
    ItemReportRow,
    LedgerReportOut,
    LedgerRow,
    PeriodReportOut,
    PeriodReportRow,
    PeriodTotalsOut,
    UploadBatchReport,
    UploadDocumentItemOut,
    UploadDocumentSummary,
    UploadFileReport,
    UploadReportOut,
)
from app.services.exchange_rates import historical_rates, rate_on_or_before

DEBIT_DIRECTIONS = (Direction.DEBIT.value, Direction.BOUGHT.value)
CREDIT_DIRECTIONS = (Direction.CREDIT.value, Direction.SOLD.value)
EXCLUDED_DUP_STATUSES = (DupStatus.POSSIBLE_DUPLICATE.value, DupStatus.CONFIRMED_DUPLICATE.value)


def _dec(value: Any) -> Decimal:
    if value is None:
        return Decimal("0")
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _report_date() -> Any:
    """Use upload time only for reporting when no transaction date was extracted."""
    return func.coalesce(Transaction.txn_date, Document.uploaded_at.cast(Date))


def _conditions(
    user_id: uuid.UUID,
    *,
    date_from: date | None,
    date_to: date | None,
    currency: str | None,
    direction: Direction | None,
    include_duplicates: bool,
    include_merged: bool,
    use_uploaded_date: bool = True,
) -> list[Any]:
    conditions: list[Any] = [
        Transaction.user_id == user_id,
        Transaction.is_current.is_(True),
        Transaction.deleted_at.is_(None),
        Document.deleted_at.is_(None),
    ]
    if not include_duplicates:
        conditions.append(Transaction.dup_status.notin_(EXCLUDED_DUP_STATUSES))
    if not include_merged:
        conditions.append(Transaction.status == TxnStatus.ACTIVE)
        conditions.append(Document.merged_into_id.is_(None))
    filter_date = _report_date() if use_uploaded_date else Transaction.txn_date
    if date_from is not None:
        conditions.append(filter_date >= date_from)
    if date_to is not None:
        conditions.append(filter_date <= date_to)
    if currency:
        conditions.append(Transaction.currency == currency.upper())
    if direction is not None:
        conditions.append(Transaction.direction == direction.value)
    return conditions


def _debit_sum() -> Any:
    return func.coalesce(
        func.sum(
            case(
                (Transaction.direction.in_(DEBIT_DIRECTIONS), Transaction.line_total),
                else_=0,
            )
        ),
        0,
    ).label("debit_total")


def _credit_sum() -> Any:
    return func.coalesce(
        func.sum(
            case(
                (Transaction.direction.in_(CREDIT_DIRECTIONS), Transaction.line_total),
                else_=0,
            )
        ),
        0,
    ).label("credit_total")


def _net_sum() -> Any:
    return func.coalesce(
        func.sum(
            case(
                (Transaction.direction.in_(CREDIT_DIRECTIONS), Transaction.line_total),
                (Transaction.direction.in_(DEBIT_DIRECTIONS), -Transaction.line_total),
                else_=0,
            )
        ),
        0,
    ).label("net_total")


def _quantity_sum() -> Any:
    return func.coalesce(func.sum(Transaction.quantity), 0).label("quantity_total")


def _amount_sum() -> Any:
    return func.coalesce(func.sum(Transaction.line_total), 0).label("amount_total")


def _totals_from(row: Any) -> dict[str, Any]:
    return {
        "count": int(row.count or 0),
        "quantity_total": _dec(row.quantity_total),
        "debit_total": _dec(row.debit_total),
        "credit_total": _dec(row.credit_total),
        "net_total": _dec(row.net_total),
    }


async def _undated_totals(
    session: AsyncSession,
    conditions: list[Any],
    *,
    use_uploaded_date: bool = True,
) -> list[CurrencyTotalsOut]:
    """Rows without a parseable date never disappear from a report."""
    report_date = _report_date() if use_uploaded_date else Transaction.txn_date
    rows = (
        await session.execute(
            select(
                Transaction.currency.label("currency"),
                func.count().label("count"),
                _quantity_sum(),
                _debit_sum(),
                _credit_sum(),
                _net_sum(),
            )
            .join(Document, Document.id == Transaction.document_id)
            .where(*conditions, report_date.is_(None))
            .group_by(Transaction.currency)
            .order_by(Transaction.currency)
        )
    ).all()
    return [CurrencyTotalsOut(currency=row.currency, **_totals_from(row)) for row in rows]


async def _period_report(
    session: AsyncSession,
    user_id: uuid.UUID,
    *,
    granularity: str,
    year: int | None,
    date_from: date | None,
    date_to: date | None,
    currency: str | None,
    direction: Direction | None,
    include_duplicates: bool,
    include_merged: bool,
) -> PeriodReportOut:
    if year is not None:
        date_from = date(year, 1, 1)
        date_to = date(year, 12, 31)

    conditions = _conditions(
        user_id,
        date_from=date_from,
        date_to=date_to,
        currency=currency,
        direction=direction,
        include_duplicates=include_duplicates,
        include_merged=include_merged,
    )
    report_date = _report_date()
    conditions.append(report_date.is_not(None))

    period = func.date_trunc(granularity, report_date).cast(Date).label("period_start")
    rows = (
        await session.execute(
            select(
                period,
                Transaction.currency.label("currency"),
                func.count().label("count"),
                _quantity_sum(),
                _amount_sum(),
                _debit_sum(),
                _credit_sum(),
                _net_sum(),
            )
            .join(Document, Document.id == Transaction.document_id)
            .where(*conditions)
            .group_by(period, Transaction.currency)
            .order_by(period, Transaction.currency)
        )
    ).all()

    report_rows = [
        PeriodReportRow(
            period_start=row.period_start,
            period_start_bs=ad_to_bs_string(row.period_start),
            currency=row.currency,
            amount_total=_dec(row.amount_total),
            **_totals_from(row),
        )
        for row in rows
    ]
    totals_by_currency: dict[str, dict[str, Any]] = {}
    for row in report_rows:
        totals = totals_by_currency.setdefault(
            row.currency,
            {
                "count": 0,
                "quantity_total": Decimal("0"),
                "debit_total": Decimal("0"),
                "credit_total": Decimal("0"),
                "net_total": Decimal("0"),
                "amount_total": Decimal("0"),
            },
        )
        totals["count"] += row.count
        totals["quantity_total"] += row.quantity_total
        totals["debit_total"] += row.debit_total
        totals["credit_total"] += row.credit_total
        totals["net_total"] += row.net_total
        totals["amount_total"] += row.amount_total

    return PeriodReportOut(
        granularity=granularity,
        rows=report_rows,
        totals=[
            PeriodTotalsOut(currency=currency_code, **totals)
            for currency_code, totals in sorted(totals_by_currency.items())
        ],
        undated=await _undated_totals(
            session,
            _conditions(
                user_id,
                date_from=None,
                date_to=None,
                currency=currency,
                direction=direction,
                include_duplicates=include_duplicates,
                include_merged=include_merged,
            ),
        ),
    )


async def monthly_report(
    session: AsyncSession,
    user_id: uuid.UUID,
    *,
    year: int | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    currency: str | None = None,
    direction: Direction | None = None,
    include_duplicates: bool = False,
    include_merged: bool = False,
) -> PeriodReportOut:
    return await _period_report(
        session,
        user_id,
        granularity="month",
        year=year,
        date_from=date_from,
        date_to=date_to,
        currency=currency,
        direction=direction,
        include_duplicates=include_duplicates,
        include_merged=include_merged,
    )


async def yearly_report(
    session: AsyncSession,
    user_id: uuid.UUID,
    *,
    year: int | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    currency: str | None = None,
    direction: Direction | None = None,
    include_duplicates: bool = False,
    include_merged: bool = False,
) -> PeriodReportOut:
    return await _period_report(
        session,
        user_id,
        granularity="year",
        year=year,
        date_from=date_from,
        date_to=date_to,
        currency=currency,
        direction=direction,
        include_duplicates=include_duplicates,
        include_merged=include_merged,
    )


async def item_report(
    session: AsyncSession,
    user_id: uuid.UUID,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    currency: str | None = None,
    direction: Direction | None = None,
    include_duplicates: bool = False,
    include_merged: bool = False,
    limit: int | None = None,
    ranking: Literal["most_spent", "least_spent"] = "most_spent",
    display_currency: str | None = None,
) -> ItemReportOut:
    conditions = _conditions(
        user_id,
        date_from=date_from,
        date_to=date_to,
        currency=currency,
        direction=direction,
        include_duplicates=include_duplicates,
        include_merged=include_merged,
    )
    conditions.append(_report_date().is_not(None))

    report_date = _report_date()
    canonical = func.min(Item.canonical_name).label("canonical_name")
    unit_token = func.min(Item.unit_token).label("unit_token")
    display_name = func.min(Transaction.item_name).label("display_name")

    rows = (
        await session.execute(
            select(
                Transaction.item_id.label("item_id"),
                canonical,
                unit_token,
                Transaction.normalized_name.label("normalized_name"),
                display_name,
                Transaction.currency.label("currency"),
                report_date.label("report_date"),
                func.count().label("transaction_count"),
                _quantity_sum(),
                _debit_sum(),
                _credit_sum(),
                _net_sum(),
            )
            .join(Document, Document.id == Transaction.document_id)
            .outerjoin(Item, Item.id == Transaction.item_id)
            .where(*conditions)
            .group_by(
                Transaction.item_id,
                Transaction.normalized_name,
                Transaction.currency,
                report_date,
            )
            .order_by(Transaction.currency, report_date, display_name)
        )
    ).all()

    target_currency = display_currency.upper() if display_currency else None
    rates_by_currency: dict[str, dict[date, Decimal]] = {}
    if target_currency:
        dates_by_currency: dict[str, list[date]] = {}
        for item_day_row in rows:
            if item_day_row.currency != target_currency:
                dates_by_currency.setdefault(item_day_row.currency, []).append(
                    item_day_row.report_date
                )
        for source_currency, report_dates in dates_by_currency.items():
            rates_by_currency[source_currency] = await historical_rates(
                source_currency,
                target_currency,
                min(report_dates),
                max(report_dates),
            )

    grouped: dict[tuple[uuid.UUID | None, str, str], dict[str, Any]] = {}
    for item_day_row in rows:
        output_currency = target_currency or item_day_row.currency
        rate = (
            rate_on_or_before(
                rates_by_currency[item_day_row.currency], item_day_row.report_date
            )
            if target_currency and item_day_row.currency != target_currency
            else Decimal("1")
        )
        key = (item_day_row.item_id, item_day_row.normalized_name, output_currency)
        totals = grouped.setdefault(
            key,
            {
                "name": (
                    item_day_row.canonical_name
                    or item_day_row.display_name
                    or item_day_row.normalized_name
                    or "Unknown"
                ),
                "unit_token": item_day_row.unit_token,
                "count": 0,
                "quantity_total": Decimal("0"),
                "debit_total": Decimal("0"),
                "credit_total": Decimal("0"),
                "source_currencies": set(),
            },
        )
        totals["source_currencies"].add(item_day_row.currency)
        totals["count"] += int(item_day_row.transaction_count or 0)
        totals["quantity_total"] += _dec(item_day_row.quantity_total)
        totals["debit_total"] += _dec(item_day_row.debit_total) * rate
        totals["credit_total"] += _dec(item_day_row.credit_total) * rate

    report_rows: list[ItemReportRow] = []
    for (item_id, normalized_name, output_currency), totals in grouped.items():
        debit_total = quantize_money(_dec(totals["debit_total"])) or Decimal("0.00")
        credit_total = quantize_money(_dec(totals["credit_total"])) or Decimal("0.00")
        if ranking == "least_spent" and debit_total <= 0:
            continue
        report_rows.append(
            ItemReportRow(
                item_id=item_id,
                name=totals["name"],
                normalized_name=normalized_name,
                unit_token=totals["unit_token"],
                currency=output_currency,
                count=totals["count"],
                quantity_total=_dec(totals["quantity_total"]),
                debit_total=debit_total,
                credit_total=credit_total,
                net_total=quantize_money(credit_total - debit_total) or Decimal("0.00"),
                source_currencies=sorted(totals["source_currencies"]),
            )
        )

    if ranking == "most_spent":
        report_rows.sort(key=lambda row: (row.currency, -row.debit_total, row.name.casefold()))
    else:
        report_rows.sort(key=lambda row: (row.currency, row.debit_total, row.name.casefold()))
    if limit is not None:
        rows_per_currency: dict[str, int] = {}
        limited_rows: list[ItemReportRow] = []
        for item_row in report_rows:
            count = rows_per_currency.get(item_row.currency, 0)
            if count >= limit:
                continue
            limited_rows.append(item_row)
            rows_per_currency[item_row.currency] = count + 1
        report_rows = limited_rows

    return ItemReportOut(
        rows=report_rows,
        undated=await _undated_totals(
            session,
            _conditions(
                user_id,
                date_from=None,
                date_to=None,
                currency=currency,
                direction=direction,
                include_duplicates=include_duplicates,
                include_merged=include_merged,
            ),
        ),
        display_currency=target_currency,
        exchange_rate_provider="Frankfurter" if target_currency else None,
    )


async def ledger_report(
    session: AsyncSession,
    user_id: uuid.UUID,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    currency: str | None = None,
    direction: Direction | None = None,
    include_duplicates: bool = False,
    include_merged: bool = False,
    offset: int = 0,
    limit: int = 50,
) -> tuple[LedgerReportOut, int]:
    conditions = _conditions(
        user_id,
        date_from=date_from,
        date_to=date_to,
        currency=currency,
        direction=direction,
        include_duplicates=include_duplicates,
        include_merged=include_merged,
        use_uploaded_date=False,
    )
    conditions.append(Transaction.txn_date.is_not(None))

    debit_amount = case(
        (Transaction.direction.in_(DEBIT_DIRECTIONS), Transaction.line_total), else_=0
    ).label("debit_amount")
    credit_amount = case(
        (Transaction.direction.in_(CREDIT_DIRECTIONS), Transaction.line_total), else_=0
    ).label("credit_amount")
    net_amount = (credit_amount - debit_amount).label("net_amount")
    order_columns = (
        Transaction.txn_date.asc(),
        Transaction.line_no.asc(),
        Transaction.created_at.asc(),
        Transaction.id.asc(),
    )
    balance = func.sum(net_amount).over(order_by=order_columns).label("balance")

    base = (
        select(
            Transaction.id.label("id"),
            Transaction.txn_date.label("txn_date"),
            Transaction.line_no.label("line_no"),
            Transaction.created_at.label("created_at"),
            Transaction.document_id.label("document_id"),
            Transaction.item_name.label("item_name"),
            Transaction.normalized_name.label("normalized_name"),
            Transaction.direction.label("direction"),
            Transaction.quantity.label("quantity"),
            Transaction.unit_price.label("unit_price"),
            Transaction.line_total.label("line_total"),
            debit_amount,
            credit_amount,
            net_amount,
            balance,
            Transaction.currency.label("currency"),
            Transaction.needs_review.label("needs_review"),
            Transaction.dup_status.label("dup_status"),
        )
        .join(Document, Document.id == Transaction.document_id)
        .where(*conditions)
        .subquery()
    )

    total = await session.scalar(select(func.count()).select_from(base)) or 0
    rows = (
        await session.execute(
            select(base)
            .order_by(
                base.c.txn_date,
                base.c.line_no,
                base.c.created_at,
                base.c.id,
            )
            .offset(offset)
            .limit(limit)
        )
    ).all()

    ledger_rows = [
        LedgerRow(
            id=row.id,
            txn_date=row.txn_date,
            txn_date_bs=ad_to_bs_string(row.txn_date),
            document_id=row.document_id,
            item_name=row.item_name,
            normalized_name=row.normalized_name,
            direction=row.direction,
            quantity=row.quantity,
            unit_price=row.unit_price,
            line_total=row.line_total,
            debit_amount=_dec(row.debit_amount),
            credit_amount=_dec(row.credit_amount),
            net_amount=_dec(row.net_amount),
            balance=_dec(row.balance),
            currency=row.currency,
            needs_review=row.needs_review,
            dup_status=row.dup_status,
        )
        for row in rows
    ]

    totals_rows = (
        await session.execute(
            select(
                Transaction.currency.label("currency"),
                func.count().label("count"),
                _quantity_sum(),
                _debit_sum(),
                _credit_sum(),
                _net_sum(),
            )
            .join(Document, Document.id == Transaction.document_id)
            .where(*conditions)
            .group_by(Transaction.currency)
            .order_by(Transaction.currency)
        )
    ).all()
    totals = [CurrencyTotalsOut(currency=row.currency, **_totals_from(row)) for row in totals_rows]

    return (
        LedgerReportOut(
            rows=ledger_rows,
            totals=totals,
            undated=await _undated_totals(
                session,
                _conditions(
                    user_id,
                    date_from=None,
                    date_to=None,
                    currency=currency,
                    direction=direction,
                    include_duplicates=include_duplicates,
                    include_merged=include_merged,
                    use_uploaded_date=False,
                ),
                use_uploaded_date=False,
            ),
        ),
        int(total),
    )


def _totals_out(values: dict[str, dict[str, Any]]) -> list[CurrencyTotalsOut]:
    return [
        CurrencyTotalsOut(currency=currency, **totals)
        for currency, totals in sorted(values.items())
    ]


def _sum_totals(
    target: dict[str, dict[str, Any]], source: list[CurrencyTotalsOut]
) -> None:
    for row in source:
        totals = target.setdefault(
            row.currency,
            {
                "count": 0,
                "quantity_total": Decimal("0"),
                "debit_total": Decimal("0"),
                "credit_total": Decimal("0"),
                "net_total": Decimal("0"),
            },
        )
        totals["count"] += row.count
        totals["quantity_total"] += row.quantity_total
        totals["debit_total"] += row.debit_total
        totals["credit_total"] += row.credit_total
        totals["net_total"] += row.net_total


async def upload_report(
    session: AsyncSession,
    user_id: uuid.UUID,
    *,
    offset: int = 0,
    limit: int = 25,
) -> tuple[UploadReportOut, int]:
    """Summarize upload batches while counting each source document only once."""
    live_document_conditions = [
        Document.user_id == user_id,
        Document.deleted_at.is_(None),
        Document.merged_into_id.is_(None),
    ]
    document_count = int(
        await session.scalar(
            select(func.count()).select_from(Document).where(*live_document_conditions)
        )
        or 0
    )

    transaction_conditions = _conditions(
        user_id,
        date_from=None,
        date_to=None,
        currency=None,
        direction=None,
        include_duplicates=False,
        include_merged=False,
    )
    grouped_rows = (
        await session.execute(
            select(
                Transaction.document_id.label("document_id"),
                Transaction.currency.label("currency"),
                func.count().label("count"),
                _quantity_sum(),
                _debit_sum(),
                _credit_sum(),
                _net_sum(),
            )
            .join(Document, Document.id == Transaction.document_id)
            .where(*transaction_conditions)
            .group_by(Transaction.document_id, Transaction.currency)
        )
    ).all()
    totals_by_document: dict[uuid.UUID, list[CurrencyTotalsOut]] = {}
    grand_totals: dict[str, dict[str, Any]] = {}
    transaction_count = 0
    for row in grouped_rows:
        totals = CurrencyTotalsOut(currency=row.currency, **_totals_from(row))
        totals_by_document.setdefault(row.document_id, []).append(totals)
        _sum_totals(grand_totals, [totals])
        transaction_count += totals.count

    item_rows = (
        await session.scalars(
            select(Transaction)
            .join(Document, Document.id == Transaction.document_id)
            .where(*transaction_conditions)
            .order_by(Transaction.document_id, Transaction.line_no, Transaction.id)
        )
    ).all()
    items_by_document: dict[uuid.UUID, list[UploadDocumentItemOut]] = {}
    for transaction in item_rows:
        items_by_document.setdefault(transaction.document_id, []).append(
            UploadDocumentItemOut(
                line_no=transaction.line_no,
                item_name=transaction.item_name,
                normalized_name=transaction.normalized_name,
                quantity=transaction.quantity,
                unit_price=transaction.unit_price,
                line_total=transaction.line_total,
                currency=transaction.currency,
                direction=transaction.direction,
            )
        )

    def document_summary(document: Document) -> UploadDocumentSummary:
        row_totals = sorted(
            totals_by_document.get(document.id, []), key=lambda totals: totals.currency
        )
        return UploadDocumentSummary(
            document_id=document.id,
            original_filename=document.original_filename,
            status=document.status,
            uploaded_at=document.uploaded_at,
            document_date=document.document_date,
            document_total=document.document_total,
            vendor=document.vendor,
            external_ref=document.external_ref,
            deleted_at=document.deleted_at,
            transaction_count=sum(totals.count for totals in row_totals),
            items=items_by_document.get(document.id, []),
            row_totals=row_totals,
        )

    total_batches = int(
        await session.scalar(
            select(func.count()).select_from(UploadBatch).where(UploadBatch.user_id == user_id)
        )
        or 0
    )
    batches = (
        await session.scalars(
            select(UploadBatch)
            .where(UploadBatch.user_id == user_id)
            .order_by(UploadBatch.created_at.desc(), UploadBatch.id)
            .offset(offset)
            .limit(limit)
        )
    ).all()
    batch_ids = [batch.id for batch in batches]
    batch_files_by_id: dict[uuid.UUID, list[UploadFileReport]] = {
        batch_id: [] for batch_id in batch_ids
    }
    batch_totals: dict[uuid.UUID, dict[str, dict[str, Any]]] = {
        batch_id: {} for batch_id in batch_ids
    }
    batch_counts: dict[uuid.UUID, int] = dict.fromkeys(batch_ids, 0)

    if batch_ids:
        file_rows = (
            await session.execute(
                select(UploadBatchItem, Document)
                .outerjoin(Document, Document.id == UploadBatchItem.document_id)
                .where(
                    UploadBatchItem.user_id == user_id,
                    UploadBatchItem.batch_id.in_(batch_ids),
                )
                .order_by(UploadBatchItem.created_at, UploadBatchItem.id)
            )
        ).all()
        for upload_item, document in file_rows:
            is_duplicate = upload_item.status == "duplicate"
            summary = document_summary(document) if document is not None else None
            batch_files_by_id[upload_item.batch_id].append(
                UploadFileReport(
                    batch_item_id=upload_item.id,
                    original_filename=upload_item.original_filename,
                    status=upload_item.status,
                    size_bytes=upload_item.size_bytes,
                    sha256=upload_item.sha256,
                    error=upload_item.error,
                    duplicate_of_document_id=document.id if is_duplicate and document else None,
                    document=summary,
                )
            )
            if (
                not is_duplicate
                and summary is not None
                and summary.deleted_at is None
                and document is not None
                and document.merged_into_id is None
            ):
                batch_counts[upload_item.batch_id] += summary.transaction_count
                _sum_totals(batch_totals[upload_item.batch_id], summary.row_totals)

    batch_reports = [
        UploadBatchReport(
            batch_id=batch.id,
            status=batch.status,
            file_count=batch.file_count,
            created_at=batch.created_at,
            finished_at=batch.finished_at,
            transaction_count=batch_counts[batch.id],
            row_totals=_totals_out(batch_totals[batch.id]),
            files=batch_files_by_id[batch.id],
        )
        for batch in batches
    ]

    unbatched = (
        await session.scalars(
            select(Document)
            .where(*live_document_conditions, Document.batch_id.is_(None))
            .order_by(Document.uploaded_at.desc(), Document.id)
        )
    ).all()
    return (
        UploadReportOut(
            batches=batch_reports,
            unbatched_documents=[document_summary(document) for document in unbatched],
            document_count=document_count,
            transaction_count=transaction_count,
            totals=_totals_out(grand_totals),
        ),
        total_batches,
    )


__all__ = ["item_report", "ledger_report", "monthly_report", "upload_report", "yearly_report"]
