"""Upload batches and per-file batch items."""

from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import BatchItemStatus, BatchStatus
from app.models.base import Base, CreatedAtMixin, UUIDPrimaryKeyMixin


class UploadBatch(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "upload_batches"
    __table_args__ = (
        CheckConstraint(
            "status IN ('processing','done','partial','failed')",
            name="status",
        ),
        CheckConstraint(
            "hint_direction IS NULL OR "
            "hint_direction IN ('bought','sold','debit','credit','unknown')",
            name="hint_direction",
        ),
        CheckConstraint(
            "hint_date_system IS NULL OR hint_date_system IN ('auto','ad','bs')",
            name="hint_date_system",
        ),
        Index("ix_upload_batches_user_created", "user_id", "created_at"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=BatchStatus.PROCESSING, server_default="processing"
    )
    file_count: Mapped[int] = mapped_column(Integer, nullable=False)
    hint_direction: Mapped[str | None] = mapped_column(String(16), nullable=True)
    hint_currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    hint_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    hint_date_system: Mapped[str | None] = mapped_column(String(8), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class UploadBatchItem(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "upload_batch_items"
    __table_args__ = (
        CheckConstraint(
            "status IN ('processing','done','duplicate','failed')",
            name="status",
        ),
        CheckConstraint("size_bytes IS NULL OR size_bytes >= 0", name="size_non_negative"),
        Index("ix_upload_batch_items_batch", "batch_id", "status"),
    )

    batch_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("upload_batches.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    original_filename: Mapped[str] = mapped_column(Text, nullable=False)
    stored_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    document_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("documents.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=BatchItemStatus.PROCESSING,
        server_default=text("'processing'"),
    )
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
