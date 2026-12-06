"""Soft merging of transactions, items and documents, plus undo.

Merges never delete user data. Absorbed transactions become ``merged`` with a
``merged_into_id``; documents are soft-deleted and linked to the primary; items
are canonicalisation helpers, so absorbed rows are re-pointed and recreated on
undo. Every operation stores a JSON snapshot for exact reversal.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from fastapi import status as http_status
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import (
    CandidateStatus,
    Direction,
    DuplicateKind,
    DupStatus,
    MergeKind,
    MergeSuggestionStatus,
    TxnStatus,
)
from app.core.exceptions import AppError, ConflictError, NotFoundError
from app.dedupe.fingerprint import pair_key, transaction_ref
from app.models import (
    Document,
    DuplicateCandidate,
    Item,
    ItemAlias,
    MergeDismissal,
    MergeOperation,
    MergeSuggestion,
    Transaction,
    User,
)
from app.normalizers.items import normalize_item_name

logger = logging.getLogger(__name__)

_TXN_FIELDS = {
    "item_name",
    "normalized_name",
    "quantity",
    "unit_price",
    "line_total",
    "direction",
    "txn_date",
    "currency",
    "external_ref",
    "needs_review",
}


def _serialise(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    return value


def _snapshot_txn(txn: Transaction) -> dict[str, Any]:
    return {
        "id": _serialise(txn.id),
        "item_name": txn.item_name,
        "normalized_name": txn.normalized_name,
        "quantity": _serialise(txn.quantity),
        "unit_price": _serialise(txn.unit_price),
        "line_total": _serialise(txn.line_total),
        "direction": txn.direction,
        "txn_date": _serialise(txn.txn_date),
        "currency": txn.currency,
        "external_ref": txn.external_ref,
        "needs_review": txn.needs_review,
        "dup_status": txn.dup_status,
        "dup_of_id": _serialise(txn.dup_of_id),
        "status": txn.status,
        "merged_into_id": _serialise(txn.merged_into_id),
    }


def _restore_txn(txn: Transaction, snapshot: dict[str, Any]) -> None:
    txn.item_name = snapshot["item_name"]
    txn.normalized_name = snapshot["normalized_name"]
    txn.quantity = _parse_decimal(snapshot.get("quantity"))
    txn.unit_price = _parse_decimal(snapshot.get("unit_price"))
    txn.line_total = _parse_decimal(snapshot.get("line_total"))
    txn.direction = snapshot["direction"]
    txn.txn_date = _parse_date(snapshot.get("txn_date"))
    txn.currency = snapshot["currency"]
    txn.external_ref = snapshot.get("external_ref")
    txn.needs_review = bool(snapshot.get("needs_review"))
    txn.dup_status = snapshot.get("dup_status", DupStatus.UNIQUE)
    txn.dup_of_id = _parse_uuid(snapshot.get("dup_of_id"))
    txn.status = snapshot.get("status", TxnStatus.ACTIVE)
    txn.merged_into_id = _parse_uuid(snapshot.get("merged_into_id"))


def _parse_decimal(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise AppError(
            f"Invalid decimal value '{value}'",
            code="validation_error",
            status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
        ) from exc


def _parse_date(value: Any) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError as exc:
        raise AppError(
            f"Invalid date value '{value}'",
            code="validation_error",
            status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
        ) from exc


def _parse_datetime(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value))
    except ValueError as exc:
        raise AppError(
            f"Invalid datetime value '{value}'",
            code="validation_error",
            status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
        ) from exc


def _parse_uuid(value: Any) -> uuid.UUID | None:
    if value in (None, ""):
        return None
    return uuid.UUID(str(value))


def _apply_overrides(primary: Transaction, overrides: dict[str, Any] | None) -> None:
    if not overrides:
        return
    for field, value in overrides.items():
        if field not in _TXN_FIELDS:
            raise AppError(
                f"Field '{field}' cannot be overridden",
                code="validation_error",
                status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
            )
        if field in {"quantity", "unit_price", "line_total"}:
            setattr(primary, field, _parse_decimal(value))
        elif field == "txn_date":
            primary.txn_date = _parse_date(value)
        elif field == "direction":
            try:
                primary.direction = Direction(str(value).lower()).value
            except ValueError as exc:
                raise AppError(
                    f"Invalid direction '{value}'",
                    code="validation_error",
                    status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
                ) from exc
        elif field == "needs_review":
            primary.needs_review = bool(value)
        else:
            setattr(primary, field, value)
    if "item_name" in overrides and "normalized_name" not in overrides:
        primary.normalized_name, _unit = normalize_item_name(primary.item_name)


async def _fetch_transactions(
    session: AsyncSession, user: User, ids: list[uuid.UUID]
) -> list[Transaction]:
    unique_ids = list(dict.fromkeys(ids))
    rows = (
        await session.scalars(
            select(Transaction).where(
                Transaction.user_id == user.id, Transaction.id.in_(unique_ids)
            )
        )
    ).all()
    if len(rows) != len(unique_ids):
        raise NotFoundError("One or more transactions were not found")
    return list(rows)


async def _confirm_candidates(
    session: AsyncSession,
    user: User,
    *,
    kinds: list[str],
    refs: set[str],
) -> list[uuid.UUID]:
    candidates = (
        await session.scalars(
            select(DuplicateCandidate).where(
                DuplicateCandidate.user_id == user.id,
                DuplicateCandidate.kind.in_(kinds),
                DuplicateCandidate.status == CandidateStatus.PENDING,
            )
        )
    ).all()
    confirmed: list[uuid.UUID] = []
    now = datetime.now(UTC)
    for candidate in candidates:
        if candidate.primary_ref in refs and candidate.duplicate_ref in refs:
            candidate.status = CandidateStatus.CONFIRMED
            candidate.resolved_at = now
            confirmed.append(candidate.id)
    return confirmed


async def _apply_transaction_merge(
    session: AsyncSession,
    user: User,
    *,
    primary_id: uuid.UUID,
    member_ids: list[uuid.UUID],
    field_overrides: dict[str, Any] | None,
    combine_quantities: bool,
    suggestion: MergeSuggestion | None,
) -> MergeOperation:
    ids = [primary_id, *member_ids]
    transactions = await _fetch_transactions(session, user, ids)
    primary = next(txn for txn in transactions if txn.id == primary_id)
    members = [txn for txn in transactions if txn.id != primary_id]

    if (
        primary.status != TxnStatus.ACTIVE
        or not primary.is_current
        or primary.deleted_at is not None
    ):
        raise ConflictError("Primary transaction is already merged")
    for member in members:
        if (
            member.status != TxnStatus.ACTIVE
            or not member.is_current
            or member.deleted_at is not None
        ):
            raise ConflictError(f"Transaction {member.id} is not active")
    existing_operation = await session.scalar(
        select(MergeOperation.id)
        .where(
            MergeOperation.user_id == user.id,
            MergeOperation.kind == MergeKind.TRANSACTION,
            MergeOperation.undone_at.is_(None),
            or_(
                MergeOperation.primary_id.in_(ids),
                or_(*(MergeOperation.member_ids.has_key(str(record_id)) for record_id in ids)),
            ),
        )
        .limit(1)
    )
    if existing_operation is not None:
        raise ConflictError("Undo existing transaction merges before merging these rows")

    snapshot: dict[str, Any] = {
        "kind": MergeKind.TRANSACTION,
        "primary": _snapshot_txn(primary),
        "members": {str(member.id): _snapshot_txn(member) for member in members},
    }

    _apply_overrides(primary, field_overrides)
    if combine_quantities:
        quantities = [txn.quantity for txn in [primary, *members] if txn.quantity is not None]
        primary.quantity = sum(quantities, Decimal("0")) if quantities else None

    for member in members:
        member.status = TxnStatus.MERGED
        member.merged_into_id = primary.id
        member.dup_status = DupStatus.CONFIRMED_DUPLICATE
        member.dup_of_id = primary.id

    refs = {transaction_ref(txn.id) for txn in transactions}
    candidate_ids = await _confirm_candidates(
        session,
        user,
        kinds=[DuplicateKind.ROW_EXACT, DuplicateKind.ROW_FUZZY],
        refs=refs,
    )
    snapshot["candidates"] = [str(candidate_id) for candidate_id in candidate_ids]
    snapshot["suggestion_id"] = str(suggestion.id) if suggestion else None

    operation = MergeOperation(
        user_id=user.id,
        suggestion_id=suggestion.id if suggestion else None,
        kind=MergeKind.TRANSACTION,
        primary_id=primary.id,
        member_ids=[str(member.id) for member in members],
        snapshot=snapshot,
        field_overrides=field_overrides or None,
        combine_quantities=combine_quantities,
    )
    session.add(operation)
    return operation


async def _apply_item_merge(
    session: AsyncSession,
    user: User,
    *,
    primary_id: uuid.UUID,
    member_ids: list[uuid.UUID],
    field_overrides: dict[str, Any] | None,
    suggestion: MergeSuggestion | None,
) -> MergeOperation:
    ids = list(dict.fromkeys([primary_id, *member_ids]))
    items = (
        await session.scalars(select(Item).where(Item.user_id == user.id, Item.id.in_(ids)))
    ).all()
    if len(items) != len(ids):
        raise NotFoundError("One or more items were not found")

    primary = next(item for item in items if item.id == primary_id)
    duplicates = [item for item in items if item.id != primary_id]

    moved_aliases: dict[str, str] = {}
    created_aliases: list[str] = []
    transaction_rows = (
        await session.scalars(
            select(Transaction).where(
                Transaction.user_id == user.id,
                Transaction.item_id.in_([item.id for item in duplicates]),
            )
        )
    ).all()
    transaction_items = {str(txn.id): str(txn.item_id) for txn in transaction_rows}

    snapshot: dict[str, Any] = {
        "kind": MergeKind.ITEM,
        "primary": {
            "id": str(primary.id),
            "canonical_name": primary.canonical_name,
            "normalized_name": primary.normalized_name,
            "unit_token": primary.unit_token,
        },
        "items": [
            {
                "id": str(item.id),
                "canonical_name": item.canonical_name,
                "normalized_name": item.normalized_name,
                "unit_token": item.unit_token,
            }
            for item in duplicates
        ],
        "transactions": transaction_items,
        "suggestion_id": str(suggestion.id) if suggestion else None,
    }

    if field_overrides:
        name = field_overrides.get("canonical_name")
        if name:
            primary.canonical_name = str(name)

    for txn in transaction_rows:
        txn.item_id = primary.id

    for duplicate in duplicates:
        aliases = (
            await session.scalars(select(ItemAlias).where(ItemAlias.item_id == duplicate.id))
        ).all()
        for alias in aliases:
            alias.item_id = primary.id
            moved_aliases[str(alias.id)] = str(duplicate.id)
        if duplicate.normalized_name != primary.normalized_name:
            existing = await session.scalar(
                select(ItemAlias).where(
                    ItemAlias.user_id == user.id,
                    ItemAlias.alias_normalized == duplicate.normalized_name,
                )
            )
            if existing is None:
                alias = ItemAlias(
                    user_id=user.id,
                    alias_normalized=duplicate.normalized_name,
                    item_id=primary.id,
                )
                session.add(alias)
                await session.flush()
                created_aliases.append(str(alias.id))
            else:
                existing.item_id = primary.id
                moved_aliases[str(existing.id)] = str(duplicate.id)
        await session.delete(duplicate)

    snapshot["moved_aliases"] = moved_aliases
    snapshot["created_aliases"] = created_aliases

    operation = MergeOperation(
        user_id=user.id,
        suggestion_id=suggestion.id if suggestion else None,
        kind=MergeKind.ITEM,
        primary_id=primary.id,
        member_ids=[str(item.id) for item in duplicates],
        snapshot=snapshot,
        field_overrides=field_overrides or None,
        combine_quantities=False,
    )
    session.add(operation)
    return operation


async def _apply_document_merge(
    session: AsyncSession,
    user: User,
    *,
    primary_id: uuid.UUID,
    member_ids: list[uuid.UUID],
    field_overrides: dict[str, Any] | None,
    suggestion: MergeSuggestion | None,
) -> MergeOperation:
    ids = list(dict.fromkeys([primary_id, *member_ids]))
    documents = (
        await session.scalars(
            select(Document).where(Document.user_id == user.id, Document.id.in_(ids))
        )
    ).all()
    if len(documents) != len(ids):
        raise NotFoundError("One or more documents were not found")

    primary = next(document for document in documents if document.id == primary_id)
    duplicates = [document for document in documents if document.id != primary_id]

    duplicate_ids = [document.id for document in duplicates]
    transactions = (
        await session.scalars(
            select(Transaction).where(
                Transaction.user_id == user.id,
                Transaction.document_id.in_(duplicate_ids),
                Transaction.is_current.is_(True),
                Transaction.deleted_at.is_(None),
                Transaction.status == TxnStatus.ACTIVE,
            )
        )
    ).all()

    snapshot: dict[str, Any] = {
        "kind": MergeKind.DOCUMENT,
        "primary": {
            "id": str(primary.id),
            "vendor": primary.vendor,
            "external_ref": primary.external_ref,
        },
        "documents": {
            str(document.id): {
                "deleted_at": _serialise(document.deleted_at),
                "merged_into_id": _serialise(document.merged_into_id),
            }
            for document in duplicates
        },
        "transactions": {
            str(txn.id): {
                "dup_status": txn.dup_status,
                "dup_of_id": _serialise(txn.dup_of_id),
            }
            for txn in transactions
        },
        "suggestion_id": str(suggestion.id) if suggestion else None,
    }

    if field_overrides:
        if "vendor" in field_overrides:
            primary.vendor = field_overrides["vendor"]
        if "external_ref" in field_overrides:
            primary.external_ref = field_overrides["external_ref"]

    now = datetime.now(UTC)
    for document in duplicates:
        document.merged_into_id = primary.id
        document.deleted_at = now
    for txn in transactions:
        txn.dup_status = DupStatus.CONFIRMED_DUPLICATE

    refs = {f"doc:{document.id}" for document in documents}
    candidate_ids = await _confirm_candidates(
        session, user, kinds=[DuplicateKind.IMAGE_SIMILAR], refs=refs
    )
    snapshot["candidates"] = [str(candidate_id) for candidate_id in candidate_ids]

    operation = MergeOperation(
        user_id=user.id,
        suggestion_id=suggestion.id if suggestion else None,
        kind=MergeKind.DOCUMENT,
        primary_id=primary.id,
        member_ids=[str(document.id) for document in duplicates],
        snapshot=snapshot,
        field_overrides=field_overrides or None,
        combine_quantities=False,
    )
    session.add(operation)
    return operation


async def _apply_kind(
    session: AsyncSession,
    user: User,
    *,
    kind: str,
    primary_id: uuid.UUID,
    member_ids: list[uuid.UUID],
    field_overrides: dict[str, Any] | None,
    combine_quantities: bool,
    suggestion: MergeSuggestion | None,
) -> MergeOperation:
    if kind == MergeKind.TRANSACTION:
        return await _apply_transaction_merge(
            session,
            user,
            primary_id=primary_id,
            member_ids=member_ids,
            field_overrides=field_overrides,
            combine_quantities=combine_quantities,
            suggestion=suggestion,
        )
    if kind == MergeKind.ITEM:
        return await _apply_item_merge(
            session,
            user,
            primary_id=primary_id,
            member_ids=member_ids,
            field_overrides=field_overrides,
            suggestion=suggestion,
        )
    if kind == MergeKind.DOCUMENT:
        return await _apply_document_merge(
            session,
            user,
            primary_id=primary_id,
            member_ids=member_ids,
            field_overrides=field_overrides,
            suggestion=suggestion,
        )
    raise AppError(
        f"Unknown merge kind '{kind}'",
        code="validation_error",
        status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
    )


async def _get_suggestion(
    session: AsyncSession, user: User, suggestion_id: uuid.UUID, *, pending_only: bool
) -> MergeSuggestion:
    suggestion = await session.get(MergeSuggestion, suggestion_id)
    if suggestion is None or suggestion.user_id != user.id:
        raise NotFoundError("Merge suggestion not found")
    if pending_only and suggestion.status != MergeSuggestionStatus.PENDING:
        raise ConflictError("Merge suggestion is no longer pending")
    return suggestion


def _suggestion_ids(suggestion: MergeSuggestion) -> tuple[uuid.UUID, list[uuid.UUID]]:
    ids = [uuid.UUID(str(member)) for member in suggestion.member_ids]
    primary = suggestion.proposed_primary_id or ids[0]
    return primary, [member for member in ids if member != primary]


async def _mark_suggestion_applied(suggestion: MergeSuggestion) -> None:
    suggestion.status = MergeSuggestionStatus.APPLIED
    suggestion.resolved_at = datetime.now(UTC)


async def apply_suggestion(
    session: AsyncSession,
    user: User,
    suggestion_id: uuid.UUID,
    *,
    field_overrides: dict[str, Any] | None = None,
    combine_quantities: bool = False,
) -> MergeOperation:
    suggestion = await _get_suggestion(session, user, suggestion_id, pending_only=True)
    primary_id, member_ids = _suggestion_ids(suggestion)
    operation = await _apply_kind(
        session,
        user,
        kind=suggestion.kind,
        primary_id=primary_id,
        member_ids=member_ids,
        field_overrides=field_overrides,
        combine_quantities=combine_quantities,
        suggestion=suggestion,
    )
    await _mark_suggestion_applied(suggestion)
    await session.commit()
    await session.refresh(operation)
    return operation


async def bulk_apply(
    session: AsyncSession,
    user: User,
    suggestion_ids: list[uuid.UUID],
    *,
    field_overrides: dict[str, Any] | None = None,
    combine_quantities: bool = False,
) -> list[MergeOperation]:
    operations: list[MergeOperation] = []
    try:
        for suggestion_id in suggestion_ids:
            suggestion = await _get_suggestion(session, user, suggestion_id, pending_only=True)
            primary_id, member_ids = _suggestion_ids(suggestion)
            operation = await _apply_kind(
                session,
                user,
                kind=suggestion.kind,
                primary_id=primary_id,
                member_ids=member_ids,
                field_overrides=field_overrides,
                combine_quantities=combine_quantities,
                suggestion=suggestion,
            )
            await _mark_suggestion_applied(suggestion)
            operations.append(operation)
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    for operation in operations:
        await session.refresh(operation)
    return operations


async def manual_merge(
    session: AsyncSession,
    user: User,
    *,
    kind: str,
    primary_id: uuid.UUID,
    member_ids: list[uuid.UUID],
    field_overrides: dict[str, Any] | None = None,
    combine_quantities: bool = False,
) -> MergeOperation:
    operation = await _apply_kind(
        session,
        user,
        kind=kind,
        primary_id=primary_id,
        member_ids=member_ids,
        field_overrides=field_overrides,
        combine_quantities=combine_quantities,
        suggestion=None,
    )
    await session.commit()
    await session.refresh(operation)
    return operation


async def dismiss_suggestion(
    session: AsyncSession, user: User, suggestion_id: uuid.UUID
) -> MergeSuggestion:
    suggestion = await _get_suggestion(session, user, suggestion_id, pending_only=True)
    members = [uuid.UUID(str(member)) for member in suggestion.member_ids]

    if suggestion.kind == MergeKind.TRANSACTION:
        kinds: list[str] = [DuplicateKind.ROW_EXACT.value, DuplicateKind.ROW_FUZZY.value]
    elif suggestion.kind == MergeKind.DOCUMENT:
        kinds = [DuplicateKind.IMAGE_SIMILAR.value]
    else:
        kinds = [suggestion.kind]

    for first, second in _pairs(members):
        for kind in kinds:
            await _add_dismissal(session, user, kind=kind, first=first, second=second)

    suggestion.status = MergeSuggestionStatus.DISMISSED
    suggestion.resolved_at = datetime.now(UTC)
    await session.commit()
    await session.refresh(suggestion)
    return suggestion


async def _add_dismissal(
    session: AsyncSession,
    user: User,
    *,
    kind: str,
    first: object,
    second: object,
) -> None:
    key = pair_key(kind, first, second)
    exists = await session.scalar(
        select(MergeDismissal.id).where(
            MergeDismissal.user_id == user.id,
            MergeDismissal.kind == kind,
            MergeDismissal.pair_key == key,
        )
    )
    if exists is None:
        session.add(MergeDismissal(user_id=user.id, kind=kind, pair_key=key))


async def review_candidate(
    session: AsyncSession,
    user: User,
    candidate_id: uuid.UUID,
    *,
    confirm: bool,
) -> DuplicateCandidate:
    """Confirm or reject one duplicate candidate.

    Rejecting remembers the pair as a dismissal so the scanner never surfaces it
    again. Confirming marks the later row as a confirmed duplicate without
    deleting anything.
    """
    candidate = await session.get(DuplicateCandidate, candidate_id)
    if candidate is None or candidate.user_id != user.id:
        raise NotFoundError("Duplicate candidate not found")

    desired = CandidateStatus.CONFIRMED if confirm else CandidateStatus.REJECTED
    if candidate.status == desired:
        return candidate
    if candidate.status != CandidateStatus.PENDING:
        raise ConflictError(f"Duplicate candidate is already {candidate.status}")

    now = datetime.now(UTC)
    candidate.status = desired
    candidate.resolved_at = now

    row_kind = candidate.kind in {DuplicateKind.ROW_EXACT, DuplicateKind.ROW_FUZZY}
    _, _, primary_raw = candidate.primary_ref.partition(":")
    _, _, duplicate_raw = candidate.duplicate_ref.partition(":")
    try:
        primary_id: uuid.UUID | None = uuid.UUID(primary_raw)
        duplicate_id: uuid.UUID | None = uuid.UUID(duplicate_raw)
    except ValueError:  # pragma: no cover - refs are generated internally
        primary_id = None
        duplicate_id = None

    if row_kind and duplicate_id is not None:
        duplicate = await session.get(Transaction, duplicate_id)
        if duplicate is not None and duplicate.user_id == user.id:
            if confirm:
                duplicate.dup_status = DupStatus.CONFIRMED_DUPLICATE
                duplicate.dup_of_id = primary_id
            else:
                # Only clear the marker if no other live candidate still claims it.
                other = await session.scalar(
                    select(DuplicateCandidate.id).where(
                        DuplicateCandidate.user_id == user.id,
                        DuplicateCandidate.id != candidate.id,
                        DuplicateCandidate.duplicate_ref == candidate.duplicate_ref,
                        DuplicateCandidate.status.in_(
                            [CandidateStatus.PENDING, CandidateStatus.CONFIRMED]
                        ),
                    )
                )
                if other is None and duplicate.dup_of_id == primary_id:
                    duplicate.dup_status = DupStatus.UNIQUE
                    duplicate.dup_of_id = None

    if not confirm:
        await _add_dismissal(
            session,
            user,
            kind=candidate.kind,
            first=candidate.primary_ref,
            second=candidate.duplicate_ref,
        )
        suggestion_kind = MergeKind.TRANSACTION if row_kind else MergeKind.DOCUMENT
        if primary_id is not None and duplicate_id is not None:
            await _dismiss_matching_suggestions(
                session,
                user,
                kind=suggestion_kind,
                member_ids={str(primary_id), str(duplicate_id)},
                now=now,
            )

    await session.commit()
    await session.refresh(candidate)
    return candidate


async def _dismiss_matching_suggestions(
    session: AsyncSession,
    user: User,
    *,
    kind: str,
    member_ids: set[str],
    now: datetime,
) -> None:
    suggestions = (
        await session.scalars(
            select(MergeSuggestion).where(
                MergeSuggestion.user_id == user.id,
                MergeSuggestion.kind == kind,
                MergeSuggestion.status == MergeSuggestionStatus.PENDING,
            )
        )
    ).all()
    for suggestion in suggestions:
        members = {str(member) for member in suggestion.member_ids}
        if member_ids <= members:
            suggestion.status = MergeSuggestionStatus.DISMISSED
            suggestion.resolved_at = now


async def auto_apply_exact_transactions(session: AsyncSession, user: User) -> int:
    """Apply only perfect transaction matches when the user opted in."""
    if not user.auto_merge_exact:
        return 0

    suggestions = (
        await session.scalars(
            select(MergeSuggestion)
            .where(
                MergeSuggestion.user_id == user.id,
                MergeSuggestion.kind == MergeKind.TRANSACTION,
                MergeSuggestion.status == MergeSuggestionStatus.PENDING,
            )
            .order_by(MergeSuggestion.created_at, MergeSuggestion.id)
        )
    ).all()

    applied = 0
    for suggestion in suggestions:
        primary_id, member_ids = _suggestion_ids(suggestion)
        rows = await _fetch_transactions(session, user, [primary_id, *member_ids])
        fingerprints = {row.fingerprint for row in rows}
        if None in fingerprints or len(fingerprints) != 1:
            continue
        await _apply_kind(
            session,
            user,
            kind=MergeKind.TRANSACTION,
            primary_id=primary_id,
            member_ids=member_ids,
            field_overrides=None,
            combine_quantities=False,
            suggestion=suggestion,
        )
        await _mark_suggestion_applied(suggestion)
        applied += 1

    if applied:
        await session.commit()
    return applied


async def document_has_applied_merges(
    session: AsyncSession, user_id: uuid.UUID, document_id: uuid.UUID
) -> bool:
    """True when reprocessing would invalidate an applied transaction/document merge."""
    conditions = [
        and_(
            MergeOperation.kind == MergeKind.DOCUMENT,
            or_(
                MergeOperation.primary_id == document_id,
                MergeOperation.member_ids.has_key(str(document_id)),
            ),
        )
    ]

    transaction_ids = (
        await session.scalars(
            select(Transaction.id).where(
                Transaction.user_id == user_id,
                Transaction.document_id == document_id,
            )
        )
    ).all()
    if transaction_ids:
        member_conditions = [
            MergeOperation.member_ids.has_key(str(transaction_id))
            for transaction_id in transaction_ids
        ]
        conditions.append(
            and_(
                MergeOperation.kind == MergeKind.TRANSACTION,
                or_(
                    MergeOperation.primary_id.in_(transaction_ids),
                    or_(*member_conditions),
                ),
            )
        )

    found = await session.scalar(
        select(MergeOperation.id)
        .where(
            MergeOperation.user_id == user_id,
            MergeOperation.undone_at.is_(None),
            or_(*conditions),
        )
        .limit(1)
    )
    return found is not None


def _pairs(items: list[uuid.UUID]) -> list[tuple[uuid.UUID, uuid.UUID]]:
    pairs: list[tuple[uuid.UUID, uuid.UUID]] = []
    for index, first in enumerate(items):
        for second in items[index + 1 :]:
            pairs.append((first, second))
    return pairs


async def undo_operation(
    session: AsyncSession, user: User, operation_id: uuid.UUID
) -> MergeOperation:
    operation = await session.get(MergeOperation, operation_id)
    if operation is None or operation.user_id != user.id:
        raise NotFoundError("Merge operation not found")
    if operation.undone_at is not None:
        raise ConflictError("Merge operation was already undone")

    snapshot: dict[str, Any] = operation.snapshot or {}
    kind = snapshot.get("kind", operation.kind)

    if kind == MergeKind.TRANSACTION:
        await _undo_transaction(session, user, snapshot)
    elif kind == MergeKind.ITEM:
        await _undo_item(session, user, snapshot)
    elif kind == MergeKind.DOCUMENT:
        await _undo_document(session, user, snapshot)

    suggestion_id = snapshot.get("suggestion_id")
    if suggestion_id:
        suggestion = await session.get(MergeSuggestion, uuid.UUID(str(suggestion_id)))
        if suggestion is not None:
            suggestion.status = MergeSuggestionStatus.UNDONE
            suggestion.resolved_at = datetime.now(UTC)

    for candidate_raw in snapshot.get("candidates", []):
        candidate = await session.get(DuplicateCandidate, uuid.UUID(str(candidate_raw)))
        if candidate is not None:
            candidate.status = CandidateStatus.PENDING
            candidate.resolved_at = None

    operation.undone_at = datetime.now(UTC)
    await session.commit()
    await session.refresh(operation)
    return operation


async def _undo_transaction(session: AsyncSession, user: User, snapshot: dict[str, Any]) -> None:
    primary_snapshot = snapshot.get("primary") or {}
    primary_id = primary_snapshot.get("id")
    members = snapshot.get("members") or {}

    for member_raw, member_snapshot in members.items():
        member = await session.get(Transaction, uuid.UUID(str(member_raw)))
        if member is not None and member.user_id == user.id:
            _restore_txn(member, member_snapshot)

    if primary_id:
        primary = await session.get(Transaction, uuid.UUID(str(primary_id)))
        if primary is not None and primary.user_id == user.id:
            _restore_txn(primary, primary_snapshot)


async def _undo_item(session: AsyncSession, user: User, snapshot: dict[str, Any]) -> None:
    primary_snapshot = snapshot.get("primary") or {}
    primary_raw = primary_snapshot.get("id")
    if primary_raw:
        primary = await session.get(Item, uuid.UUID(str(primary_raw)))
        if primary is not None and primary.user_id == user.id:
            primary.canonical_name = primary_snapshot["canonical_name"]
            primary.normalized_name = primary_snapshot["normalized_name"]
            primary.unit_token = primary_snapshot.get("unit_token")

    item_snapshots = snapshot.get("items") or []
    restored_ids: dict[str, uuid.UUID] = {}
    for item_snapshot in item_snapshots:
        item_id = uuid.UUID(str(item_snapshot["id"]))
        item = await session.get(Item, item_id)
        if item is None:
            item = Item(
                id=item_id,
                user_id=user.id,
                canonical_name=item_snapshot["canonical_name"],
                normalized_name=item_snapshot["normalized_name"],
                unit_token=item_snapshot.get("unit_token"),
            )
            session.add(item)
        restored_ids[str(item_id)] = item_id

    for txn_raw, old_item_raw in (snapshot.get("transactions") or {}).items():
        txn = await session.get(Transaction, uuid.UUID(str(txn_raw)))
        if txn is not None and txn.user_id == user.id:
            txn.item_id = uuid.UUID(str(old_item_raw))

    for alias_raw, old_item_raw in (snapshot.get("moved_aliases") or {}).items():
        alias = await session.get(ItemAlias, uuid.UUID(str(alias_raw)))
        if alias is not None and alias.user_id == user.id:
            alias.item_id = uuid.UUID(str(old_item_raw))

    for alias_raw in snapshot.get("created_aliases") or []:
        alias = await session.get(ItemAlias, uuid.UUID(str(alias_raw)))
        if alias is not None:
            await session.delete(alias)


async def _undo_document(session: AsyncSession, user: User, snapshot: dict[str, Any]) -> None:
    primary_snapshot = snapshot.get("primary") or {}
    primary_raw = primary_snapshot.get("id")
    if primary_raw:
        primary = await session.get(Document, uuid.UUID(str(primary_raw)))
        if primary is not None and primary.user_id == user.id:
            primary.vendor = primary_snapshot.get("vendor")
            primary.external_ref = primary_snapshot.get("external_ref")

    for document_raw, document_snapshot in (snapshot.get("documents") or {}).items():
        document = await session.get(Document, uuid.UUID(str(document_raw)))
        if document is not None and document.user_id == user.id:
            document.deleted_at = _parse_datetime(document_snapshot.get("deleted_at"))
            document.merged_into_id = _parse_uuid(document_snapshot.get("merged_into_id"))

    for txn_raw, txn_snapshot in (snapshot.get("transactions") or {}).items():
        txn = await session.get(Transaction, uuid.UUID(str(txn_raw)))
        if txn is not None and txn.user_id == user.id:
            txn.dup_status = txn_snapshot.get("dup_status", DupStatus.UNIQUE)
            txn.dup_of_id = _parse_uuid(txn_snapshot.get("dup_of_id"))


async def preview_suggestion(
    session: AsyncSession, user: User, suggestion_id: uuid.UUID
) -> dict[str, Any]:
    suggestion = await _get_suggestion(session, user, suggestion_id, pending_only=False)
    primary_id, _ = _suggestion_ids(suggestion)
    members = [uuid.UUID(str(member)) for member in suggestion.member_ids]

    payload: dict[str, Any] = {
        "suggestion": suggestion,
        "primary": None,
        "members": [],
        "conflicts": {},
    }
    if suggestion.kind == MergeKind.TRANSACTION:
        txn_rows = await _fetch_transactions(session, user, members)
        by_id = {row.id: row for row in txn_rows}
        payload["primary"] = by_id.get(primary_id)
        payload["members"] = txn_rows
        payload["conflicts"] = _transaction_conflicts(txn_rows)
    elif suggestion.kind == MergeKind.ITEM:
        item_rows = (
            await session.scalars(select(Item).where(Item.user_id == user.id, Item.id.in_(members)))
        ).all()
        payload["primary"] = next((row for row in item_rows if row.id == primary_id), None)
        payload["members"] = list(item_rows)
    elif suggestion.kind == MergeKind.DOCUMENT:
        document_rows = (
            await session.scalars(
                select(Document).where(Document.user_id == user.id, Document.id.in_(members))
            )
        ).all()
        payload["primary"] = next((row for row in document_rows if row.id == primary_id), None)
        payload["members"] = list(document_rows)
    return payload


def _transaction_conflicts(rows: list[Transaction]) -> dict[str, list[Any]]:
    fields = (
        "item_name",
        "quantity",
        "unit_price",
        "line_total",
        "direction",
        "txn_date",
        "currency",
        "external_ref",
    )
    conflicts: dict[str, list[Any]] = {}
    for field in fields:
        values = {_serialise(getattr(row, field)) for row in rows}
        if len(values) > 1:
            conflicts[field] = sorted(value for value in values if value is not None)
    return conflicts


__all__ = [
    "apply_suggestion",
    "auto_apply_exact_transactions",
    "bulk_apply",
    "dismiss_suggestion",
    "document_has_applied_merges",
    "manual_merge",
    "preview_suggestion",
    "review_candidate",
    "undo_operation",
]
