"""Merge suggestions, dismissal memory and audit/undo operations."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import MergeKind, MergeSuggestionStatus
from app.models.base import Base, CreatedAtMixin, UUIDPrimaryKeyMixin


class MergeSuggestion(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "merge_suggestions"
    __table_args__ = (
        CheckConstraint("kind IN ('transaction','item','document')", name="kind"),
        CheckConstraint("score >= 0 AND score <= 1", name="score_range"),
        CheckConstraint("status IN ('pending','applied','dismissed','undone')", name="status"),
        CheckConstraint("jsonb_typeof(member_ids) = 'array'", name="members_array"),
        CheckConstraint("jsonb_typeof(reasons) = 'array'", name="reasons_array"),
        UniqueConstraint("user_id", "kind", "signature", name="uq_merge_suggestions_signature"),
        Index("ix_merge_suggestions_list", "user_id", "kind", "status", "created_at"),
        Index(
            "ix_merge_suggestions_members",
            "member_ids",
            postgresql_using="gin",
            postgresql_ops={"member_ids": "jsonb_path_ops"},
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    batch_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("upload_batches.id", ondelete="SET NULL"), nullable=True
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default=MergeKind.TRANSACTION)
    member_ids: Mapped[list[Any]] = mapped_column(JSONB, nullable=False)
    proposed_primary_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    score: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    reasons: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    signature: Mapped[str] = mapped_column(String(40), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=MergeSuggestionStatus.PENDING,
        server_default=text("'pending'"),
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MergeDismissal(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "merge_dismissals"
    __table_args__ = (
        UniqueConstraint("user_id", "kind", "pair_key", name="uq_merge_dismissals_pair"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    pair_key: Mapped[str] = mapped_column(String(40), nullable=False)


class MergeOperation(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "merge_operations"
    __table_args__ = (
        CheckConstraint("kind IN ('transaction','item','document')", name="kind"),
        Index("ix_merge_operations_user", "user_id", "applied_at"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    suggestion_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("merge_suggestions.id", ondelete="SET NULL"), nullable=True
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    primary_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    member_ids: Mapped[list[Any]] = mapped_column(JSONB, nullable=False)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    field_overrides: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    combine_quantities: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    applied_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    undone_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
