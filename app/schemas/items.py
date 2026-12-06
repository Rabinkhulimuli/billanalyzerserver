"""Canonical item and alias models."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


class ItemOut(BaseModel):
    id: uuid.UUID
    canonical_name: str
    normalized_name: str
    unit_token: str | None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ItemAliasOut(BaseModel):
    id: uuid.UUID
    alias_normalized: str
    item_id: uuid.UUID
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ItemDetailOut(ItemOut):
    aliases: list[ItemAliasOut] = []
    transactions: list[ItemTransactionOut] = []


class ItemTransactionOut(BaseModel):
    id: uuid.UUID
    item_id: uuid.UUID | None
    document_id: uuid.UUID
    batch_id: uuid.UUID | None
    document_filename: str
    document_status: str
    document_uploaded_at: datetime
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


class AliasCreateIn(BaseModel):
    alias: str = Field(min_length=1, max_length=200)


__all__ = ["AliasCreateIn", "ItemAliasOut", "ItemDetailOut", "ItemOut"]
