"""Canonical items and alias management."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_session
from app.core.exceptions import AppError, ConflictError, NotFoundError
from app.core.pagination import Pagination, pagination_params
from app.core.responses import success
from app.models import Document, Item, ItemAlias, Transaction, User
from app.normalizers.items import normalize_item_name
from app.schemas.items import (
    AliasCreateIn,
    ItemAliasOut,
    ItemDetailOut,
    ItemOut,
    ItemTransactionOut,
)
from app.services.items import get_canonical_item, list_canonical_items

router = APIRouter(prefix="/items", tags=["items"])


async def _get_item(session: AsyncSession, user: User, item_id: uuid.UUID) -> Item:
    item = await get_canonical_item(session, user.id, item_id)
    if item is None:
        raise NotFoundError("Item not found")
    return item


async def _aliases(session: AsyncSession, user: User, item_id: uuid.UUID) -> list[ItemAlias]:
    return list(
        await session.scalars(
            select(ItemAlias)
            .where(ItemAlias.user_id == user.id, ItemAlias.item_id == item_id)
            .order_by(ItemAlias.alias_normalized, ItemAlias.id)
        )
    )


@router.get("", summary="List canonical items")
async def list_items(
    q: str | None = Query(None, max_length=200, description="Search canonical or alias text"),
    pagination: Pagination = Depends(pagination_params),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    rows, total = await list_canonical_items(
        session,
        user.id,
        query=q,
        offset=pagination.offset,
        limit=pagination.page_size,
    )
    return success([ItemOut.model_validate(row) for row in rows], pagination.meta(total))


@router.get("/{item_id}", summary="Get an item with aliases and source transactions")
async def get_item(
    item_id: uuid.UUID,
    include_deleted: bool = Query(False, description="Include soft-deleted transaction rows"),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    item = await _get_item(session, user, item_id)
    aliases = await _aliases(session, user, item.id)
    transaction_conditions = [
        Transaction.user_id == user.id,
        Transaction.item_id == item.id,
        Transaction.is_current.is_(True),
        Document.user_id == user.id,
        Document.deleted_at.is_(None),
        Document.merged_into_id.is_(None),
    ]
    if not include_deleted:
        transaction_conditions.append(Transaction.deleted_at.is_(None))
    rows = (
        await session.execute(
            select(Transaction, Document)
            .join(Document, Document.id == Transaction.document_id)
            .where(*transaction_conditions)
            .order_by(Document.uploaded_at.desc(), Transaction.line_no, Transaction.id)
        )
    ).all()
    base = ItemOut.model_validate(item)
    return success(
        ItemDetailOut(
            **base.model_dump(),
            aliases=[ItemAliasOut.model_validate(alias) for alias in aliases],
            transactions=[
                ItemTransactionOut(
                    id=transaction.id,
                    item_id=transaction.item_id,
                    document_id=document.id,
                    batch_id=document.batch_id,
                    document_filename=document.original_filename,
                    document_status=document.status,
                    document_uploaded_at=document.uploaded_at,
                    line_no=transaction.line_no,
                    item_name=transaction.item_name,
                    normalized_name=transaction.normalized_name,
                    status=transaction.status,
                    merged_into_id=transaction.merged_into_id,
                    dup_status=transaction.dup_status,
                    txn_date=transaction.txn_date,
                    quantity=transaction.quantity,
                    unit_price=transaction.unit_price,
                    line_total=transaction.line_total,
                    currency=transaction.currency,
                    direction=transaction.direction,
                    external_ref=transaction.external_ref,
                    needs_review=transaction.needs_review,
                    deleted_at=transaction.deleted_at,
                    is_current=transaction.is_current,
                )
                for transaction, document in rows
            ],
        )
    )


@router.get("/{item_id}/aliases", summary="List an item's aliases")
async def list_aliases(
    item_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    item = await _get_item(session, user, item_id)
    aliases = await _aliases(session, user, item.id)
    return success([ItemAliasOut.model_validate(alias) for alias in aliases])


@router.post("/{item_id}/aliases", summary="Add an alias to an item")
async def create_alias(
    item_id: uuid.UUID,
    payload: AliasCreateIn,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    item = await _get_item(session, user, item_id)
    normalized, _unit = normalize_item_name(payload.alias)
    if not normalized:
        raise AppError(
            "Alias must contain letters or digits",
            code="validation_error",
            status_code=422,
        )

    existing = await session.scalar(
        select(ItemAlias).where(
            ItemAlias.user_id == user.id, ItemAlias.alias_normalized == normalized
        )
    )
    if existing is not None:
        if existing.item_id == item.id:
            return success(ItemAliasOut.model_validate(existing))
        raise ConflictError("Alias is already mapped to another item")

    conflicting_item = await session.scalar(
        select(Item.id).where(
            Item.user_id == user.id,
            Item.normalized_name == normalized,
            Item.id != item.id,
        )
    )
    if conflicting_item is not None:
        raise ConflictError("Alias matches another item's canonical name")

    alias = ItemAlias(user_id=user.id, alias_normalized=normalized, item_id=item.id)
    session.add(alias)
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise ConflictError("Alias already exists") from exc
    await session.refresh(alias)
    return success(ItemAliasOut.model_validate(alias))


@router.delete("/{item_id}/aliases/{alias_id}", summary="Remove an item alias")
async def delete_alias(
    item_id: uuid.UUID,
    alias_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    item = await _get_item(session, user, item_id)
    alias = await session.get(ItemAlias, alias_id)
    if alias is None or alias.user_id != user.id or alias.item_id != item.id:
        raise NotFoundError("Alias not found")
    await session.delete(alias)
    await session.commit()
    return success({"id": alias_id, "deleted": True})
