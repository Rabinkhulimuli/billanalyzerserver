"""Upload, batch and document response models."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class UploadItemOut(BaseModel):
    batch_item_id: uuid.UUID
    original_filename: str
    status: str
    document_id: uuid.UUID | None = None
    duplicate_of_document_id: uuid.UUID | None = None
    sha256: str | None = None
    size_bytes: int | None = None
    error: str | None = None


class UploadResultOut(BaseModel):
    batch_id: uuid.UUID
    status: str
    file_count: int
    created_at: datetime
    finished_at: datetime | None = None
    items: list[UploadItemOut]


class BatchItemOut(BaseModel):
    id: uuid.UUID
    original_filename: str
    status: str
    document_id: uuid.UUID | None
    sha256: str | None
    size_bytes: int | None
    error: str | None
    created_at: datetime
    finished_at: datetime | None

    model_config = ConfigDict(from_attributes=True)


class BatchOut(BaseModel):
    id: uuid.UUID
    status: str
    file_count: int
    hint_direction: str | None
    hint_currency: str | None
    hint_date: date | None
    hint_date_system: str | None
    created_at: datetime
    finished_at: datetime | None

    model_config = ConfigDict(from_attributes=True)


class BatchDetailOut(BatchOut):
    items: list[BatchItemOut] = []


class DocumentOut(BaseModel):
    id: uuid.UUID
    batch_id: uuid.UUID | None
    original_filename: str
    mime_type: str
    size_bytes: int
    sha256: str
    status: str
    error: str | None
    document_date: date | None
    document_total: Decimal | None
    vendor: str | None
    external_ref: str | None
    duplicate_of_document_id: uuid.UUID | None = None
    uploaded_at: datetime
    processed_at: datetime | None
    deleted_at: datetime | None

    model_config = ConfigDict(from_attributes=True)


class DocumentItemOut(BaseModel):
    id: uuid.UUID
    line_no: int
    item_name: str
    normalized_name: str
    status: str
    merged_into_id: uuid.UUID | None
    dup_status: str
    txn_date: date | None
    quantity: Decimal | None
    unit_price: Decimal | None
    line_total: Decimal | None
    currency: str
    direction: str
    external_ref: str | None
    needs_review: bool
    deleted_at: datetime | None
    is_current: bool

    model_config = ConfigDict(from_attributes=True)


class DocumentDetailOut(DocumentOut):
    transactions: list[DocumentItemOut] = Field(default_factory=list)


class DocumentGroupOut(BaseModel):
    id: uuid.UUID
    batch_id: uuid.UUID | None
    original_filename: str
    status: str
    uploaded_at: datetime

    model_config = ConfigDict(from_attributes=True)


class DocumentTransactionSourceOut(DocumentItemOut):
    document_id: uuid.UUID
    document_name: str
    batch_id: uuid.UUID | None
    document_uploaded_at: datetime


class DuplicateSourceRecordsOut(BaseModel):
    documents: list[DocumentGroupOut] = Field(default_factory=list)
    transactions: list[DocumentTransactionSourceOut] = Field(default_factory=list)


class DocumentItemUpdateIn(BaseModel):
    item_name: str = Field(min_length=1, max_length=500)
    quantity: Decimal | None = Field(..., max_digits=14, decimal_places=3, allow_inf_nan=False)
    unit_price: Decimal | None = Field(..., max_digits=14, decimal_places=2, allow_inf_nan=False)
    line_total: Decimal | None = Field(..., max_digits=14, decimal_places=2, allow_inf_nan=False)

    model_config = ConfigDict(extra="forbid")

    @field_validator("item_name")
    @classmethod
    def _trim_item_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("item_name must not be blank")
        return cleaned


class DocumentItemReviewIn(BaseModel):
    needs_review: bool

    model_config = ConfigDict(extra="forbid")


class ReprocessOut(BaseModel):
    document_id: uuid.UUID
    job_id: uuid.UUID
    status: str


class DocumentDuplicateResolutionIn(BaseModel):
    action: Literal["replace", "keep_both"]

    model_config = ConfigDict(extra="forbid")


class DocumentDuplicateResolutionOut(BaseModel):
    document_id: uuid.UUID
    existing_document_id: uuid.UUID
    resolution: Literal["replaced", "kept_both"]
