"""Duplicate candidate request/response models."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict


class DuplicateCandidateOut(BaseModel):
    id: uuid.UUID
    kind: str
    primary_ref: str
    duplicate_ref: str
    primary_id: uuid.UUID | None = None
    duplicate_id: uuid.UUID | None = None
    score: float
    status: str
    details: dict[str, Any] = {}
    created_at: datetime
    resolved_at: datetime | None = None


class DuplicateScanOut(BaseModel):
    document_candidates: int
    row_exact: int
    row_fuzzy: int
    suggestions: int
    auto_merged: int = 0


class DuplicateReviewIn(BaseModel):
    status: Literal["confirmed", "rejected"]


class DuplicateCandidateDetailOut(DuplicateCandidateOut):
    model_config = ConfigDict(from_attributes=True)
