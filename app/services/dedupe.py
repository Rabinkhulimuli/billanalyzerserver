"""Duplicate detection and merge-suggestion generation.

Row duplicates come from identical fingerprints (exact) or from the same date,
direction and amount with a similar item name (fuzzy). Image duplicates use the
stored perceptual hash. Candidates feed the actionable ``merge_suggestions``
layer; dismissed pairs are remembered so they never resurface.
"""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.enums import (
    CandidateStatus,
    DuplicateKind,
    DupStatus,
    MergeKind,
    MergeSuggestionStatus,
)
from app.dedupe.fingerprint import document_ref, pair_key, suggestion_signature, transaction_ref
from app.dedupe.matchers import (
    UnionFind,
    amounts_equal,
    name_similarity,
    phash_distance,
    phash_similarity,
)
from app.models import (
    Document,
    DuplicateCandidate,
    Item,
    MergeDismissal,
    MergeSuggestion,
    Transaction,
    User,
)

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class ScanResult:
    document_candidates: int = 0
    row_exact: int = 0
    row_fuzzy: int = 0
    suggestions: int = 0


@dataclass(slots=True)
class _Pair:
    primary_ref: str
    duplicate_ref: str
    score: float
    details: dict[str, object] = field(default_factory=dict)


def _canonical(a: uuid.UUID, b: uuid.UUID) -> tuple[uuid.UUID, uuid.UUID]:
    return (a, b) if a.int < b.int else (b, a)


async def _dismissed_pairs(session: AsyncSession, user_id: uuid.UUID, kind: str) -> set[str]:
    rows = await session.scalars(
        select(MergeDismissal.pair_key).where(
            MergeDismissal.user_id == user_id, MergeDismissal.kind == kind
        )
    )
    return set(rows)


async def _existing_candidates(
    session: AsyncSession, user_id: uuid.UUID
) -> set[tuple[str, str, str]]:
    rows = await session.execute(
        select(
            DuplicateCandidate.kind,
            DuplicateCandidate.primary_ref,
            DuplicateCandidate.duplicate_ref,
        ).where(DuplicateCandidate.user_id == user_id)
    )
    return {(kind, primary, duplicate) for kind, primary, duplicate in rows}


async def _image_pairs(
    session: AsyncSession, user_id: uuid.UUID, settings: Settings
) -> list[_Pair]:
    documents = (
        await session.scalars(
            select(Document)
            .where(
                Document.user_id == user_id,
                Document.deleted_at.is_(None),
                Document.phash.is_not(None),
            )
            .order_by(Document.uploaded_at, Document.id)
        )
    ).all()
    pairs: list[_Pair] = []
    for index, first in enumerate(documents):
        for second in documents[index + 1 :]:
            distance = phash_distance(first.phash, second.phash)
            if distance > settings.phash_max_distance:
                continue
            primary, duplicate = (
                (first, second)
                if (first.uploaded_at, first.id.int) <= (second.uploaded_at, second.id.int)
                else (second, first)
            )
            pairs.append(
                _Pair(
                    primary_ref=document_ref(primary.id),
                    duplicate_ref=document_ref(duplicate.id),
                    score=round(phash_similarity(first.phash, second.phash), 4),
                    details={"phash_distance": distance},
                )
            )
    return pairs


def _row_pairs(
    transactions: Iterable[Transaction], settings: Settings, dismissed: set[str]
) -> list[_Pair]:
    ordered = sorted(transactions, key=lambda txn: (txn.created_at, txn.id.int))
    pairs: list[_Pair] = []
    seen: set[tuple[uuid.UUID, uuid.UUID]] = set()

    by_fingerprint: dict[str, list[Transaction]] = defaultdict(list)
    for txn in ordered:
        if txn.fingerprint:
            by_fingerprint[txn.fingerprint].append(txn)

    for group in by_fingerprint.values():
        for later in group[1:]:
            primary = group[0]
            key = _canonical(primary.id, later.id)
            if pair_key(DuplicateKind.ROW_EXACT, *key) in dismissed:
                continue
            seen.add(key)
            pairs.append(
                _Pair(
                    primary_ref=transaction_ref(primary.id),
                    duplicate_ref=transaction_ref(later.id),
                    score=1.0,
                    details={"reason": "identical fingerprint"},
                )
            )

    by_date: dict[object, list[Transaction]] = defaultdict(list)
    for txn in ordered:
        if txn.txn_date is not None:
            by_date[txn.txn_date].append(txn)

    for group in by_date.values():
        for index, first in enumerate(group):
            for second in group[index + 1 :]:
                key = _canonical(first.id, second.id)
                if key in seen:
                    continue
                if pair_key(DuplicateKind.ROW_FUZZY, *key) in dismissed:
                    continue
                if first.direction != second.direction or first.currency != second.currency:
                    continue
                if not amounts_equal(
                    first.line_total, second.line_total, settings.fuzzy_amount_tolerance
                ):
                    continue
                similarity = name_similarity(first.normalized_name, second.normalized_name)
                if similarity < settings.fuzzy_name_threshold:
                    continue
                seen.add(key)
                pairs.append(
                    _Pair(
                        primary_ref=transaction_ref(first.id),
                        duplicate_ref=transaction_ref(second.id),
                        score=round(similarity / 100.0, 4),
                        details={
                            "name_similarity": round(similarity, 2),
                            "amount": str(first.line_total),
                            "date": first.txn_date.isoformat() if first.txn_date else None,
                        },
                    )
                )
    return pairs


async def _persist_candidates(
    session: AsyncSession,
    user_id: uuid.UUID,
    kind: str,
    pairs: list[_Pair],
    existing: set[tuple[str, str, str]],
) -> int:
    created = 0
    for pair in pairs:
        key = (kind, pair.primary_ref, pair.duplicate_ref)
        if key in existing:
            continue
        existing.add(key)
        session.add(
            DuplicateCandidate(
                user_id=user_id,
                kind=kind,
                primary_ref=pair.primary_ref,
                duplicate_ref=pair.duplicate_ref,
                score=pair.score,
                status=CandidateStatus.PENDING,
                details=dict(pair.details),
            )
        )
        created += 1
    return created


async def _mark_row_duplicates(session: AsyncSession, pairs: list[_Pair]) -> None:
    for pair in pairs:
        _, _, duplicate_id = pair.duplicate_ref.partition(":")
        _, _, primary_id = pair.primary_ref.partition(":")
        try:
            duplicate_uuid = uuid.UUID(duplicate_id)
            primary_uuid = uuid.UUID(primary_id)
        except ValueError:  # pragma: no cover - refs are generated internally
            continue
        duplicate = await session.get(Transaction, duplicate_uuid)
        if duplicate is None or duplicate.dup_status != DupStatus.UNIQUE:
            continue
        duplicate.dup_status = DupStatus.POSSIBLE_DUPLICATE
        duplicate.dup_of_id = primary_uuid


async def detect_duplicates(session: AsyncSession, user: User, settings: Settings) -> ScanResult:
    """Insert new duplicate candidates (documents and transaction rows)."""
    result = ScanResult()
    existing = await _existing_candidates(session, user.id)

    documents_dismissed = await _dismissed_pairs(session, user.id, DuplicateKind.IMAGE_SIMILAR)
    image_pairs = [
        pair
        for pair in await _image_pairs(session, user.id, settings)
        if pair_key(
            DuplicateKind.IMAGE_SIMILAR,
            pair.primary_ref,
            pair.duplicate_ref,
        )
        not in documents_dismissed
    ]
    result.document_candidates = await _persist_candidates(
        session, user.id, DuplicateKind.IMAGE_SIMILAR, image_pairs, existing
    )

    transactions = (
        await session.scalars(
            select(Transaction).where(
                Transaction.user_id == user.id,
                Transaction.is_current.is_(True),
                Transaction.deleted_at.is_(None),
                Transaction.status == "active",
            )
        )
    ).all()
    row_dismissed: set[str] = set()
    row_dismissed |= await _dismissed_pairs(session, user.id, DuplicateKind.ROW_EXACT)
    row_dismissed |= await _dismissed_pairs(session, user.id, DuplicateKind.ROW_FUZZY)
    row_pairs = _row_pairs(transactions, settings, row_dismissed)

    exact = [pair for pair in row_pairs if pair.score >= 1.0]
    fuzzy = [pair for pair in row_pairs if pair.score < 1.0]
    result.row_exact = await _persist_candidates(
        session, user.id, DuplicateKind.ROW_EXACT, exact, existing
    )
    result.row_fuzzy = await _persist_candidates(
        session, user.id, DuplicateKind.ROW_FUZZY, fuzzy, existing
    )
    await _mark_row_duplicates(session, row_pairs)

    await session.commit()
    logger.info(
        "Duplicate scan complete",
        extra={
            "document_id": None,
            "job_id": None,
        },
    )
    return result


async def _transaction_clusters(
    session: AsyncSession, user: User, dismissed: set[str]
) -> list[list[uuid.UUID]]:
    candidates = (
        await session.scalars(
            select(DuplicateCandidate).where(
                DuplicateCandidate.user_id == user.id,
                DuplicateCandidate.kind.in_([DuplicateKind.ROW_EXACT, DuplicateKind.ROW_FUZZY]),
                DuplicateCandidate.status == CandidateStatus.PENDING,
            )
        )
    ).all()

    edges: list[tuple[uuid.UUID, uuid.UUID]] = []
    for candidate in candidates:
        if pair_key(candidate.kind, candidate.primary_ref, candidate.duplicate_ref) in dismissed:
            continue
        _, _, primary_raw = candidate.primary_ref.partition(":")
        _, _, duplicate_raw = candidate.duplicate_ref.partition(":")
        try:
            edges.append((uuid.UUID(primary_raw), uuid.UUID(duplicate_raw)))
        except ValueError:  # pragma: no cover - refs are generated internally
            continue

    ids = {member for edge in edges for member in edge}
    clusters = UnionFind(ids)
    for first, second in edges:
        clusters.union(first, second)
    return clusters.clusters()


async def _document_clusters(
    session: AsyncSession, user: User, dismissed: set[str]
) -> list[list[uuid.UUID]]:
    candidates = (
        await session.scalars(
            select(DuplicateCandidate).where(
                DuplicateCandidate.user_id == user.id,
                DuplicateCandidate.kind == DuplicateKind.IMAGE_SIMILAR,
                DuplicateCandidate.status == CandidateStatus.PENDING,
            )
        )
    ).all()

    edges: list[tuple[uuid.UUID, uuid.UUID]] = []
    for candidate in candidates:
        if pair_key(candidate.kind, candidate.primary_ref, candidate.duplicate_ref) in dismissed:
            continue
        _, _, primary_raw = candidate.primary_ref.partition(":")
        _, _, duplicate_raw = candidate.duplicate_ref.partition(":")
        try:
            edges.append((uuid.UUID(primary_raw), uuid.UUID(duplicate_raw)))
        except ValueError:  # pragma: no cover
            continue

    ids = {member for edge in edges for member in edge}
    clusters = UnionFind(ids)
    for first, second in edges:
        clusters.union(first, second)
    return clusters.clusters()


def _item_pairs(
    items: list[Item], settings: Settings, dismissed: set[str]
) -> list[tuple[Item, Item, float]]:
    ordered = sorted(items, key=lambda item: (item.created_at, item.id.int))
    pairs: list[tuple[Item, Item, float]] = []
    for index, first in enumerate(ordered):
        for second in ordered[index + 1 :]:
            if pair_key(MergeKind.ITEM, first.id, second.id) in dismissed:
                continue
            similarity = name_similarity(first.normalized_name, second.normalized_name)
            if similarity >= settings.item_cluster_threshold:
                pairs.append((first, second, similarity))
    return pairs


async def generate_suggestions(session: AsyncSession, user: User, settings: Settings) -> int:
    """Create pending merge suggestions from existing candidates and item names."""
    created = 0
    known_signatures = set(
        await session.scalars(
            select(MergeSuggestion.signature).where(MergeSuggestion.user_id == user.id)
        )
    )

    transaction_dismissed = set()
    transaction_dismissed |= await _dismissed_pairs(session, user.id, DuplicateKind.ROW_EXACT)
    transaction_dismissed |= await _dismissed_pairs(session, user.id, DuplicateKind.ROW_FUZZY)

    for members in await _transaction_clusters(session, user, transaction_dismissed):
        signature = suggestion_signature(MergeKind.TRANSACTION, members)
        if signature in known_signatures:
            continue
        known_signatures.add(signature)
        transactions = (
            await session.scalars(
                select(Transaction)
                .where(Transaction.id.in_(members))
                .order_by(Transaction.created_at, Transaction.id)
            )
        ).all()
        if len(transactions) != len(members):
            continue
        session.add(
            MergeSuggestion(
                user_id=user.id,
                kind=MergeKind.TRANSACTION,
                member_ids=[str(member) for member in members],
                proposed_primary_id=transactions[0].id,
                score=0.9,
                reasons=["similar date, amount and item name"],
                signature=signature,
                status=MergeSuggestionStatus.PENDING,
            )
        )
        created += 1

    document_dismissed = await _dismissed_pairs(session, user.id, DuplicateKind.IMAGE_SIMILAR)
    for members in await _document_clusters(session, user, document_dismissed):
        signature = suggestion_signature(MergeKind.DOCUMENT, members)
        if signature in known_signatures:
            continue
        known_signatures.add(signature)
        documents = (
            await session.scalars(
                select(Document)
                .where(Document.id.in_(members))
                .order_by(Document.uploaded_at, Document.id)
            )
        ).all()
        if len(documents) != len(members):
            continue
        session.add(
            MergeSuggestion(
                user_id=user.id,
                kind=MergeKind.DOCUMENT,
                member_ids=[str(member) for member in members],
                proposed_primary_id=documents[0].id,
                score=0.8,
                reasons=["visually similar documents"],
                signature=signature,
                status=MergeSuggestionStatus.PENDING,
            )
        )
        created += 1

    items = (await session.scalars(select(Item).where(Item.user_id == user.id))).all()
    item_dismissed = await _dismissed_pairs(session, user.id, MergeKind.ITEM)
    item_edges = _item_pairs(list(items), settings, item_dismissed)
    ids = {item.id for first, second, _score in item_edges for item in (first, second)}
    clusters = UnionFind(ids)
    for first, second, _score in item_edges:
        clusters.union(first.id, second.id)
    for members in clusters.clusters():
        signature = suggestion_signature(MergeKind.ITEM, members)
        if signature in known_signatures:
            continue
        known_signatures.add(signature)
        ordered_items = sorted(
            [item for item in items if item.id in set(members)],
            key=lambda item: (item.created_at, item.id.int),
        )
        if len(ordered_items) != len(members):
            continue
        session.add(
            MergeSuggestion(
                user_id=user.id,
                kind=MergeKind.ITEM,
                member_ids=[str(member) for member in members],
                proposed_primary_id=ordered_items[0].id,
                score=round(
                    min(
                        name_similarity(first.normalized_name, second.normalized_name)
                        for first, second, _score in item_edges
                        if first.id in set(members) and second.id in set(members)
                    )
                    / 100.0,
                    4,
                ),
                reasons=["similar item names"],
                signature=signature,
                status=MergeSuggestionStatus.PENDING,
            )
        )
        created += 1

    await session.commit()
    return created


async def scan_and_suggest(session: AsyncSession, user: User, settings: Settings) -> ScanResult:
    result = await detect_duplicates(session, user, settings)
    result.suggestions = await generate_suggestions(session, user, settings)
    return result


__all__ = [
    "ScanResult",
    "detect_duplicates",
    "generate_suggestions",
    "scan_and_suggest",
]
