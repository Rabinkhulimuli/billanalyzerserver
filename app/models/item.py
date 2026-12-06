"""Canonical items and alias mappings."""

from __future__ import annotations

import uuid

from sqlalchemy import ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CreatedAtMixin, UUIDPrimaryKeyMixin


class Item(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "items"
    __table_args__ = (UniqueConstraint("user_id", "normalized_name", name="uq_items_user_norm"),)

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    canonical_name: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_name: Mapped[str] = mapped_column(Text, nullable=False)
    unit_token: Mapped[str | None] = mapped_column(String(32), nullable=True)


class ItemAlias(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "item_aliases"
    __table_args__ = (
        UniqueConstraint("user_id", "alias_normalized", name="uq_item_aliases_user_alias"),
        Index("ix_item_aliases_item", "user_id", "item_id"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    alias_normalized: Mapped[str] = mapped_column(Text, nullable=False)
    item_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("items.id", ondelete="CASCADE"), nullable=False
    )
