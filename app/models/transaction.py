"""Canonical transaction rows."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import DateSource, Direction, DupStatus, TxnStatus
from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class Transaction(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "transactions"
    __table_args__ = (
        CheckConstraint("line_no >= 0", name="line_no_non_negative"),
        CheckConstraint(
            "direction IN ('bought','sold','debit','credit','unknown')", name="direction"
        ),
        CheckConstraint("date_source IN ('extracted','inferred','missing')", name="date_source"),
        CheckConstraint(
            "source_date_system IS NULL OR source_date_system IN ('ad','bs')",
            name="source_date_system",
        ),
        CheckConstraint(
            "dup_status IN ('unique','possible_duplicate','confirmed_duplicate','ignored')",
            name="dup_status",
        ),
        CheckConstraint("status IN ('active','merged')", name="status"),
        CheckConstraint("confidence >= 0 AND confidence <= 1", name="confidence_range"),
        CheckConstraint("dup_of_id IS NULL OR dup_of_id <> id", name="no_self_duplicate"),
        CheckConstraint("merged_into_id IS NULL OR merged_into_id <> id", name="no_self_merge"),
        CheckConstraint(
            "(status = 'merged') = (merged_into_id IS NOT NULL)", name="merged_consistency"
        ),
        Index(
            "ux_transactions_run_line",
            "extraction_run_id",
            "line_no",
            unique=True,
            postgresql_where=text("extraction_run_id IS NOT NULL"),
        ),
        Index("ix_transactions_user_date", "user_id", "txn_date"),
        Index("ix_transactions_user_fingerprint", "user_id", "fingerprint"),
        Index("ix_transactions_user_normalized_name", "user_id", "normalized_name"),
        Index("ix_transactions_user_document", "user_id", "document_id"),
        Index(
            "ix_transactions_current_user_document",
            "user_id",
            "document_id",
            postgresql_where=text("is_current AND deleted_at IS NULL"),
        ),
        Index(
            "ix_transactions_user_dup_status",
            "user_id",
            "dup_status",
            postgresql_where=text("is_current AND status = 'active'"),
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), nullable=False
    )
    extraction_run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("extraction_runs.id", ondelete="SET NULL"), nullable=True
    )
    line_no: Mapped[int] = mapped_column(Integer, nullable=False)
    item_name: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    normalized_name: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default=""
    )
    item_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("items.id", ondelete="SET NULL"), nullable=True
    )
    quantity: Mapped[Decimal | None] = mapped_column(Numeric(14, 3), nullable=True)
    unit_price: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    line_total: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    direction: Mapped[str] = mapped_column(
        String(16), nullable=False, default=Direction.UNKNOWN, server_default=text("'unknown'")
    )
    txn_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    date_source: Mapped[str] = mapped_column(
        String(16), nullable=False, default=DateSource.MISSING, server_default=text("'missing'")
    )
    source_date_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_date_system: Mapped[str | None] = mapped_column(String(2), nullable=True)
    currency: Mapped[str] = mapped_column(
        String(3), nullable=False, default="NPR", server_default=text("'NPR'")
    )
    external_ref: Mapped[str | None] = mapped_column(Text, nullable=True)
    confidence: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.0, server_default=text("0")
    )
    needs_review: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    fingerprint: Mapped[str | None] = mapped_column(String(40), nullable=True)
    dup_status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=DupStatus.UNIQUE,
        server_default=text("'unique'"),
    )
    dup_of_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("transactions.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=TxnStatus.ACTIVE, server_default=text("'active'")
    )
    merged_into_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("transactions.id", ondelete="SET NULL"), nullable=True
    )
    merge_conflicts: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    is_current: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
