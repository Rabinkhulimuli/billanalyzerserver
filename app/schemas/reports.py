"""Monthly, yearly, item and ledger report models.

Money is always :class:`~decimal.Decimal`. Endpoints serialise with
``model_dump(mode="json")`` so amounts travel as strings, never floats.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, Field


class TotalsOut(BaseModel):
    count: int
    quantity_total: Decimal
    debit_total: Decimal
    credit_total: Decimal
    net_total: Decimal


class CurrencyTotalsOut(TotalsOut):
    currency: str


class PeriodTotalsOut(CurrencyTotalsOut):
    amount_total: Decimal


class PeriodReportRow(PeriodTotalsOut):
    period_start: date
    period_start_bs: str | None = None


class PeriodReportOut(BaseModel):
    granularity: str
    rows: list[PeriodReportRow]
    totals: list[PeriodTotalsOut]
    undated: list[CurrencyTotalsOut]


class ItemReportRow(CurrencyTotalsOut):
    item_id: uuid.UUID | None = None
    name: str
    normalized_name: str
    unit_token: str | None = None
    source_currencies: list[str] = Field(default_factory=list)


class ItemReportOut(BaseModel):
    rows: list[ItemReportRow]
    undated: list[CurrencyTotalsOut]
    display_currency: str | None = None
    exchange_rate_provider: str | None = None


class LedgerRow(BaseModel):
    id: uuid.UUID
    txn_date: date
    txn_date_bs: str | None = None
    document_id: uuid.UUID
    item_name: str
    normalized_name: str
    direction: str
    quantity: Decimal | None = None
    unit_price: Decimal | None = None
    line_total: Decimal | None = None
    debit_amount: Decimal
    credit_amount: Decimal
    net_amount: Decimal
    balance: Decimal
    currency: str
    needs_review: bool
    dup_status: str


class LedgerReportOut(BaseModel):
    rows: list[LedgerRow]
    totals: list[CurrencyTotalsOut]
    undated: list[CurrencyTotalsOut]


class UploadDocumentItemOut(BaseModel):
    line_no: int
    item_name: str
    normalized_name: str
    quantity: Decimal | None
    unit_price: Decimal | None
    line_total: Decimal | None
    currency: str
    direction: str


class UploadDocumentSummary(BaseModel):
    document_id: uuid.UUID
    original_filename: str
    status: str
    uploaded_at: datetime
    document_date: date | None
    document_total: Decimal | None
    vendor: str | None
    external_ref: str | None
    deleted_at: datetime | None
    transaction_count: int
    items: list[UploadDocumentItemOut]
    row_totals: list[CurrencyTotalsOut]


class UploadFileReport(BaseModel):
    batch_item_id: uuid.UUID
    original_filename: str
    status: str
    size_bytes: int | None
    sha256: str | None
    error: str | None
    duplicate_of_document_id: uuid.UUID | None
    document: UploadDocumentSummary | None


class UploadBatchReport(BaseModel):
    batch_id: uuid.UUID
    status: str
    file_count: int
    created_at: datetime
    finished_at: datetime | None
    transaction_count: int
    row_totals: list[CurrencyTotalsOut]
    files: list[UploadFileReport]


class UploadReportOut(BaseModel):
    batches: list[UploadBatchReport]
    unbatched_documents: list[UploadDocumentSummary]
    document_count: int
    transaction_count: int
    totals: list[CurrencyTotalsOut]


__all__ = [
    "CurrencyTotalsOut",
    "ItemReportOut",
    "ItemReportRow",
    "LedgerReportOut",
    "LedgerRow",
    "PeriodReportOut",
    "PeriodReportRow",
    "TotalsOut",
    "UploadBatchReport",
    "UploadDocumentItemOut",
    "UploadDocumentSummary",
    "UploadFileReport",
    "UploadReportOut",
]
