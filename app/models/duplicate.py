"""Low-level duplicate signals between documents or transaction rows."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import CandidateStatus, DuplicateKind
from app.models.base import Base, CreatedAtMixin, UUIDPrimaryKeyMixin


class DuplicateCandidate(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "duplicate_candidates"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('file_exact','image_similar','row_exact','row_fuzzy')", name="kind"
        ),
        CheckConstraint("score >= 0 AND score <= 1", name="score_range"),
        CheckConstraint("status IN ('pending','confirmed','rejected')", name="status"),
        CheckConstraint("primary_ref <> duplicate_ref", name="distinct_refs"),
        UniqueConstraint(
            "user_id", "kind", "primary_ref", "duplicate_ref", name="uq_duplicate_candidates_pair"
        ),
        Index("ix_duplicate_candidates_pending", "user_id", "status", "kind"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(24), nullable=False, default=DuplicateKind.ROW_EXACT)
    primary_ref: Mapped[str] = mapped_column(Text, nullable=False)
    duplicate_ref: Mapped[str] = mapped_column(Text, nullable=False)
    score: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=CandidateStatus.PENDING,
        server_default=text("'pending'"),
    )
    details: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
