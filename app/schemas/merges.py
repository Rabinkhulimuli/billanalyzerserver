"""Merge suggestion, operation and preview models."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.core.enums import MergeKind, MergeSuggestionStatus


class MergeSuggestionOut(BaseModel):
    id: uuid.UUID
    batch_id: uuid.UUID | None
    kind: str
    member_ids: list[uuid.UUID]
    proposed_primary_id: uuid.UUID | None
    score: float
    reasons: list[Any]
    status: str
    created_at: datetime
    resolved_at: datetime | None

    model_config = ConfigDict(from_attributes=True)


class MergeApplyIn(BaseModel):
    field_overrides: dict[str, Any] | None = None
    combine_quantities: bool = False


class MergeBulkApplyIn(MergeApplyIn):
    suggestion_ids: list[uuid.UUID] = Field(min_length=1)


class ManualMergeIn(BaseModel):
    kind: MergeKind
    primary_id: uuid.UUID
    member_ids: list[uuid.UUID] = Field(min_length=1)
    field_overrides: dict[str, Any] | None = None
    combine_quantities: bool = False

    @model_validator(mode="after")
    def _primary_not_member(self) -> ManualMergeIn:
        if self.primary_id in self.member_ids:
            raise ValueError("primary_id must not also appear in member_ids")
        return self


class MergeOperationOut(BaseModel):
    id: uuid.UUID
    suggestion_id: uuid.UUID | None
    kind: str
    primary_id: uuid.UUID
    member_ids: list[uuid.UUID]
    field_overrides: dict[str, Any] | None
    combine_quantities: bool
    applied_at: datetime
    undone_at: datetime | None

    model_config = ConfigDict(from_attributes=True)


class BulkMergeOut(BaseModel):
    applied: int
    operations: list[MergeOperationOut]


class DismissedSuggestionOut(BaseModel):
    id: uuid.UUID
    status: str
    resolved_at: datetime | None

    model_config = ConfigDict(from_attributes=True)


class PreviewTransactionOut(BaseModel):
    id: uuid.UUID
    document_id: uuid.UUID
    item_id: uuid.UUID | None
    item_name: str
    normalized_name: str
    quantity: Decimal | None
    unit_price: Decimal | None
    line_total: Decimal | None
    direction: str
    txn_date: date | None
    currency: str
    external_ref: str | None
    confidence: float
    needs_review: bool
    status: str
    dup_status: str

    model_config = ConfigDict(from_attributes=True)


class PreviewItemOut(BaseModel):
    id: uuid.UUID
    canonical_name: str
    normalized_name: str
    unit_token: str | None

    model_config = ConfigDict(from_attributes=True)


class PreviewDocumentOut(BaseModel):
    id: uuid.UUID
    original_filename: str
    mime_type: str
    status: str
    document_date: date | None
    document_total: Decimal | None
    vendor: str | None
    external_ref: str | None
    uploaded_at: datetime
    deleted_at: datetime | None

    model_config = ConfigDict(from_attributes=True)


class MergePreviewOut(BaseModel):
    suggestion: MergeSuggestionOut
    kind: str
    primary: dict[str, Any] | None = None
    members: list[dict[str, Any]] = []
    conflicts: dict[str, list[Any]] = {}


__all__ = [
    "BulkMergeOut",
    "DismissedSuggestionOut",
    "ManualMergeIn",
    "MergeApplyIn",
    "MergeBulkApplyIn",
    "MergeOperationOut",
    "MergePreviewOut",
    "MergeSuggestionOut",
    "MergeSuggestionStatus",
    "PreviewDocumentOut",
    "PreviewItemOut",
    "PreviewTransactionOut",
]
