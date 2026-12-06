"""Queries for canonical item records and their source transactions."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import TxnStatus
from app.models import Document, Item, ItemAlias, Transaction


def _live_transaction_exists(user_id: uuid.UUID) -> Any:
    return exists(
        select(Transaction.id)
        .join(Document, Document.id == Transaction.document_id)
        .where(
            Transaction.item_id == Item.id,
            Transaction.user_id == user_id,
            Transaction.is_current.is_(True),
            Transaction.status == TxnStatus.ACTIVE,
            Document.user_id == user_id,
            Document.deleted_at.is_(None),
            Document.merged_into_id.is_(None),
        )
    )


async def list_canonical_items(
    session: AsyncSession,
    user_id: uuid.UUID,
    *,
    query: str | None,
    offset: int,
    limit: int,
) -> tuple[list[Item], int]:
    conditions = [Item.user_id == user_id, _live_transaction_exists(user_id)]
    if query and query.strip():
        pattern = f"%{query.strip()}%"
        alias_match = select(ItemAlias.item_id).where(
            ItemAlias.user_id == user_id,
            ItemAlias.alias_normalized.ilike(pattern),
        )
        conditions.append(
            or_(
                Item.canonical_name.ilike(pattern),
                Item.normalized_name.ilike(pattern),
                Item.id.in_(alias_match),
            )
        )

    total = int(
        await session.scalar(select(func.count()).select_from(Item).where(*conditions)) or 0
    )
    items = (
        await session.scalars(
            select(Item)
            .where(*conditions)
            .order_by(Item.canonical_name, Item.id)
            .offset(offset)
            .limit(limit)
        )
    ).all()
    return list(items), total


async def get_canonical_item(
    session: AsyncSession,
    user_id: uuid.UUID,
    item_id: uuid.UUID,
) -> Item | None:
    return await session.scalar(
        select(Item).where(
            Item.id == item_id,
            Item.user_id == user_id,
            _live_transaction_exists(user_id),
        )
    )


__all__ = ["get_canonical_item", "list_canonical_items"]
