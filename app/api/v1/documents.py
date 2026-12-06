"""Document listing, inspection and soft deletion."""

from __future__ import annotations

import uuid
from contextlib import suppress
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_session
from app.core.enums import (
    CandidateStatus,
    DocumentStatus,
    DuplicateKind,
    DupStatus,
    JobStatus,
    JobType,
    MergeKind,
    MergeSuggestionStatus,
    TxnStatus,
)
from app.core.exceptions import AppError, ConflictError, NotFoundError
from app.core.pagination import Pagination, pagination_params
from app.core.responses import success
from app.dedupe.fingerprint import parse_ref, transaction_fingerprint, transaction_ref
from app.models import (
    Document,
    DuplicateCandidate,
    Item,
    ItemAlias,
    Job,
    MergeOperation,
    MergeSuggestion,
    Transaction,
    User,
)
from app.normalizers.items import clean_item_name, normalize_item_name
from app.schemas.uploads import (
    DocumentDetailOut,
    DocumentDuplicateResolutionIn,
    DocumentDuplicateResolutionOut,
    DocumentGroupOut,
    DocumentItemOut,
    DocumentItemReviewIn,
    DocumentItemUpdateIn,
    DocumentOut,
    DocumentTransactionSourceOut,
    DuplicateSourceRecordsOut,
    ReprocessOut,
)
from app.services.jobs import enqueue
from app.services.merging import document_has_applied_merges

router = APIRouter(prefix="/documents", tags=["documents"])


async def _item_for_name(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    item_name: str,
    normalized_name: str,
    unit_token: str | None,
) -> Item:
    item = await session.scalar(
        select(Item).where(
            Item.user_id == user_id,
            Item.normalized_name == normalized_name,
        )
    )
    if item is None:
        item = await session.scalar(
            select(Item)
            .join(ItemAlias, ItemAlias.item_id == Item.id)
            .where(
                Item.user_id == user_id,
                ItemAlias.user_id == user_id,
                ItemAlias.alias_normalized == normalized_name,
            )
        )
    if item is None:
        item = Item(
            user_id=user_id,
            canonical_name=item_name,
            normalized_name=normalized_name,
            unit_token=unit_token,
        )
        session.add(item)
        await session.flush()
    return item


async def _clear_pending_row_reviews(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    transaction: Transaction,
) -> None:
    reference = transaction_ref(transaction.id)
    candidates = (
        await session.scalars(
            select(DuplicateCandidate).where(
                DuplicateCandidate.user_id == user_id,
                DuplicateCandidate.kind.in_(
                    [DuplicateKind.ROW_EXACT, DuplicateKind.ROW_FUZZY]
                ),
                DuplicateCandidate.status == CandidateStatus.PENDING,
                (DuplicateCandidate.primary_ref == reference)
                | (DuplicateCandidate.duplicate_ref == reference),
            )
        )
    ).all()
    affected_duplicate_ids: set[uuid.UUID] = set()
    for candidate in candidates:
        other_ref = (
            candidate.duplicate_ref
            if candidate.primary_ref == reference
            else candidate.primary_ref
        )
        prefix, value = parse_ref(other_ref)
        if prefix == "txn":
            with suppress(ValueError):
                affected_duplicate_ids.add(uuid.UUID(value))
        await session.delete(candidate)
    await session.flush()

    for transaction_id in affected_duplicate_ids | {transaction.id}:
        row = await session.get(Transaction, transaction_id)
        if row is None or row.dup_status != DupStatus.POSSIBLE_DUPLICATE:
            continue
        live_candidate = await session.scalar(
            select(DuplicateCandidate.id)
            .where(
                DuplicateCandidate.user_id == user_id,
                DuplicateCandidate.kind.in_(
                    [DuplicateKind.ROW_EXACT, DuplicateKind.ROW_FUZZY]
                ),
                DuplicateCandidate.status.in_(
                    [CandidateStatus.PENDING, CandidateStatus.CONFIRMED]
                ),
                DuplicateCandidate.duplicate_ref == transaction_ref(row.id),
            )
            .limit(1)
        )
        if live_candidate is None:
            row.dup_status = DupStatus.UNIQUE
            row.dup_of_id = None

    suggestions = (
        await session.scalars(
            select(MergeSuggestion).where(
                MergeSuggestion.user_id == user_id,
                MergeSuggestion.kind == MergeKind.TRANSACTION,
                MergeSuggestion.status == MergeSuggestionStatus.PENDING,
                (MergeSuggestion.proposed_primary_id == transaction.id)
                | MergeSuggestion.member_ids.contains([str(transaction.id)]),
            )
        )
    ).all()
    for suggestion in suggestions:
        await session.delete(suggestion)


async def _has_active_merge(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    kind: MergeKind,
    record_id: uuid.UUID,
) -> bool:
    return (
        await session.scalar(
            select(MergeOperation.id)
            .where(
                MergeOperation.user_id == user_id,
                MergeOperation.kind == kind,
                MergeOperation.undone_at.is_(None),
                (MergeOperation.primary_id == record_id)
                | MergeOperation.member_ids.has_key(str(record_id)),
            )
            .limit(1)
        )
    ) is not None


async def _transaction_merge_locked(
    session: AsyncSession, user_id: uuid.UUID, transaction: Transaction
) -> bool:
    return await _has_active_merge(
        session,
        user_id=user_id,
        kind=MergeKind.TRANSACTION,
        record_id=transaction.id,
    )


async def _ensure_document_idle(session: AsyncSession, document: Document) -> None:
    if document.status == DocumentStatus.PROCESSING:
        raise ConflictError("Wait for document processing to finish")
    active_job = await session.scalar(
        select(Job.id)
        .where(
            Job.document_id == document.id,
            Job.job_type.in_([JobType.PROCESS_DOCUMENT, JobType.REPROCESS_DOCUMENT]),
            Job.status.in_([JobStatus.QUEUED, JobStatus.RUNNING]),
        )
        .limit(1)
    )
    if active_job is not None:
        raise ConflictError("Wait for the active document job to finish")


@router.get("", summary="List uploaded documents")
async def list_documents(
    include_deleted: bool = Query(False, description="Include soft-deleted documents"),
    include_transactions: bool = Query(
        False, description="Include current transaction rows grouped under each document"
    ),
    include_deleted_items: bool = Query(
        False, description="Include soft-deleted transaction rows when include_transactions is true"
    ),
    status: DocumentStatus | None = Query(None, description="Filter by document status"),
    batch_id: uuid.UUID | None = Query(None, description="Filter by upload batch"),
    pagination: Pagination = Depends(pagination_params),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    conditions = [Document.user_id == user.id]
    if not include_deleted:
        conditions.append(Document.deleted_at.is_(None))
    if status is not None:
        conditions.append(Document.status == status)
    if batch_id is not None:
        conditions.append(Document.batch_id == batch_id)

    total = await session.scalar(select(func.count()).select_from(Document).where(*conditions))
    rows = (
        await session.scalars(
            select(Document)
            .where(*conditions)
            .order_by(Document.uploaded_at.desc(), Document.id)
            .offset(pagination.offset)
            .limit(pagination.page_size)
        )
    ).all()
    data: list[DocumentOut | DocumentDetailOut]
    if include_transactions and rows:
        transaction_conditions = [
            Transaction.user_id == user.id,
            Transaction.document_id.in_([row.id for row in rows]),
            Transaction.is_current.is_(True),
        ]
        if not include_deleted_items:
            transaction_conditions.append(Transaction.deleted_at.is_(None))
        transactions = (
            await session.scalars(
                select(Transaction)
                .where(*transaction_conditions)
                .order_by(Transaction.document_id, Transaction.line_no, Transaction.id)
            )
        ).all()
        transactions_by_document: dict[uuid.UUID, list[DocumentItemOut]] = {}
        for transaction in transactions:
            transactions_by_document.setdefault(transaction.document_id, []).append(
                DocumentItemOut.model_validate(transaction)
            )
        data = [
            DocumentDetailOut(
                **DocumentOut.model_validate(document).model_dump(),
                transactions=transactions_by_document.get(document.id, []),
            )
            for document in rows
        ]
    else:
        data = [DocumentOut.model_validate(row) for row in rows]
    return success(data, pagination.meta(total or 0))


@router.get(
    "/source-records",
    summary="Get document and transaction labels for duplicate groups",
)
async def get_source_records(
    transaction_ids: list[uuid.UUID] = Query(default=[], alias="transaction_id"),
    document_ids: list[uuid.UUID] = Query(default=[], alias="document_id"),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    if len(transaction_ids) + len(document_ids) > 500:
        raise AppError(
            "At most 500 source record IDs may be requested",
            code="validation_error",
            status_code=422,
        )

    documents_by_id = {
        document.id: document
        for document in (
            await session.scalars(
                select(Document).where(
                    Document.user_id == user.id,
                    Document.id.in_(document_ids),
                )
            )
        ).all()
    }
    source_rows = (
        await session.execute(
            select(Transaction, Document)
            .join(Document, Document.id == Transaction.document_id)
            .where(
                Transaction.user_id == user.id,
                Transaction.id.in_(transaction_ids),
                Document.user_id == user.id,
            )
        )
    ).all()
    transactions: list[DocumentTransactionSourceOut] = []
    for transaction, document in source_rows:
        documents_by_id[document.id] = document
        transactions.append(
            DocumentTransactionSourceOut(
                **DocumentItemOut.model_validate(transaction).model_dump(),
                document_id=document.id,
                document_name=document.original_filename,
                batch_id=document.batch_id,
                document_uploaded_at=document.uploaded_at,
            )
        )

    return success(
        DuplicateSourceRecordsOut(
            documents=[
                DocumentGroupOut.model_validate(document)
                for document in sorted(
                    documents_by_id.values(),
                    key=lambda row: (row.uploaded_at, row.original_filename, row.id),
                    reverse=True,
                )
            ],
            transactions=transactions,
        )
    )


@router.get("/{document_id}", summary="Get a document")
async def get_document(
    document_id: uuid.UUID,
    include_deleted_items: bool = Query(
        False, description="Include soft-deleted transaction rows"
    ),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    document = await session.get(Document, document_id)
    if document is None or document.user_id != user.id:
        raise NotFoundError("Document not found")
    transaction_conditions = [
        Transaction.user_id == user.id,
        Transaction.document_id == document.id,
        Transaction.is_current.is_(True),
    ]
    if not include_deleted_items:
        transaction_conditions.append(Transaction.deleted_at.is_(None))
    transactions = (
        await session.scalars(
            select(Transaction)
            .where(*transaction_conditions)
            .order_by(Transaction.line_no, Transaction.id)
        )
    ).all()
    document_data = DocumentOut.model_validate(document).model_dump()
    return success(
        DocumentDetailOut(
            **document_data,
            transactions=[DocumentItemOut.model_validate(row) for row in transactions],
        )
    )


@router.post(
    "/{document_id}/resolve-duplicate",
    summary="Confirm or dismiss a voucher/reference duplicate",
    description=(
        "After extraction reports a matching vendor and voucher/reference, use "
        "action='replace' to soft-delete the previous document, or action='keep_both' "
        "to retain both documents."
    ),
)
async def resolve_document_duplicate(
    document_id: uuid.UUID,
    payload: DocumentDuplicateResolutionIn,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    document = await session.scalar(
        select(Document)
        .where(Document.id == document_id, Document.user_id == user.id)
        .with_for_update()
    )
    if document is None:
        raise NotFoundError("Document not found")
    if document.deleted_at is not None:
        raise ConflictError("Restore the document before resolving its duplicate")
    await _ensure_document_idle(session, document)

    existing_id = document.duplicate_of_document_id
    if existing_id is None:
        raise ConflictError("Document has no pending voucher/reference duplicate")
    existing = await session.scalar(
        select(Document)
        .where(Document.id == existing_id, Document.user_id == user.id)
        .with_for_update()
    )
    if existing is None or existing.deleted_at is not None:
        raise ConflictError("The matched document is no longer active")
    await _ensure_document_idle(session, existing)

    if payload.action == "replace":
        if await document_has_applied_merges(session, user.id, document.id) or (
            await document_has_applied_merges(session, user.id, existing.id)
        ):
            raise ConflictError("Undo applied merges before replacing a duplicate document")
        existing.deleted_at = datetime.now(UTC)
        await session.execute(
            update(Document)
            .where(
                Document.user_id == user.id,
                Document.id != document.id,
                Document.duplicate_of_document_id == existing.id,
                Document.deleted_at.is_(None),
            )
            .values(duplicate_of_document_id=document.id)
        )
        resolution: Literal["replaced", "kept_both"] = "replaced"
    else:
        resolution = "kept_both"

    document.duplicate_of_document_id = None
    await session.commit()
    return success(
        DocumentDuplicateResolutionOut(
            document_id=document.id,
            existing_document_id=existing.id,
            resolution=resolution,
        )
    )


@router.patch(
    "/{document_id}/transactions/{transaction_id}",
    summary="Edit a document transaction",
)
async def update_document_transaction(
    document_id: uuid.UUID,
    transaction_id: uuid.UUID,
    payload: DocumentItemUpdateIn,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    document = await session.get(Document, document_id)
    if document is None or document.user_id != user.id:
        raise NotFoundError("Document not found")
    if document.deleted_at is not None:
        raise ConflictError("Restore the document before editing its transactions")
    await _ensure_document_idle(session, document)
    transaction = await session.scalar(
        select(Transaction)
        .where(
            Transaction.id == transaction_id,
            Transaction.user_id == user.id,
            Transaction.document_id == document.id,
            Transaction.is_current.is_(True),
            Transaction.status == TxnStatus.ACTIVE,
            Transaction.deleted_at.is_(None),
        )
        .with_for_update()
    )
    if transaction is None:
        raise NotFoundError("Document transaction not found")
    if await _has_active_merge(
        session, user_id=user.id, kind=MergeKind.DOCUMENT, record_id=document.id
    ) or await _transaction_merge_locked(session, user.id, transaction):
        raise ConflictError("Undo applied merges before editing this transaction")
    if transaction.item_id and await _has_active_merge(
        session, user_id=user.id, kind=MergeKind.ITEM, record_id=transaction.item_id
    ):
        raise ConflictError("Undo the item merge before editing this transaction")

    item_name = clean_item_name(payload.item_name)
    normalized_name, unit_token = normalize_item_name(item_name)
    if not normalized_name:
        raise AppError(
            "Item name must contain letters or digits",
            code="validation_error",
            status_code=422,
        )
    try:
        item = await _item_for_name(
            session,
            user_id=user.id,
            item_name=item_name,
            normalized_name=normalized_name,
            unit_token=unit_token,
        )
        transaction.item_name = item_name
        transaction.normalized_name = item.normalized_name
        transaction.item_id = item.id
        transaction.quantity = payload.quantity
        transaction.unit_price = payload.unit_price
        transaction.line_total = payload.line_total
        transaction.fingerprint = transaction_fingerprint(
            user_id=user.id,
            normalized_name=transaction.normalized_name,
            txn_date=transaction.txn_date,
            line_total=transaction.line_total,
            quantity=transaction.quantity,
            direction=transaction.direction,
            external_ref=transaction.external_ref,
        )
        await _clear_pending_row_reviews(
            session,
            user_id=user.id,
            transaction=transaction,
        )
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise ConflictError("Item name conflicts with another update; refresh and retry") from exc
    await session.refresh(transaction)
    return success(DocumentItemOut.model_validate(transaction))


@router.patch(
    "/{document_id}/transactions/{transaction_id}/review",
    summary="Set transaction review status",
)
async def update_transaction_review(
    document_id: uuid.UUID,
    transaction_id: uuid.UUID,
    payload: DocumentItemReviewIn,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    document = await session.get(Document, document_id)
    if document is None or document.user_id != user.id:
        raise NotFoundError("Document not found")
    if document.deleted_at is not None:
        raise ConflictError("Restore the document before reviewing its transactions")
    await _ensure_document_idle(session, document)
    transaction = await session.scalar(
        select(Transaction)
        .where(
            Transaction.id == transaction_id,
            Transaction.user_id == user.id,
            Transaction.document_id == document.id,
            Transaction.is_current.is_(True),
            Transaction.status == TxnStatus.ACTIVE,
            Transaction.deleted_at.is_(None),
        )
        .with_for_update()
    )
    if transaction is None:
        raise NotFoundError("Active document transaction not found")
    if await _has_active_merge(
        session, user_id=user.id, kind=MergeKind.DOCUMENT, record_id=document.id
    ) or await _transaction_merge_locked(session, user.id, transaction):
        raise ConflictError("Undo applied merges before changing this transaction")
    transaction.needs_review = payload.needs_review
    await session.commit()
    await session.refresh(transaction)
    return success(DocumentItemOut.model_validate(transaction))


@router.delete(
    "/{document_id}/transactions/{transaction_id}",
    summary="Soft-delete a transaction row",
)
async def delete_document_transaction(
    document_id: uuid.UUID,
    transaction_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    document = await session.get(Document, document_id)
    if document is None or document.user_id != user.id:
        raise NotFoundError("Document not found")
    if document.deleted_at is not None:
        raise ConflictError("Restore the document before deleting its transactions")
    await _ensure_document_idle(session, document)
    transaction = await session.scalar(
        select(Transaction)
        .where(
            Transaction.id == transaction_id,
            Transaction.user_id == user.id,
            Transaction.document_id == document.id,
            Transaction.is_current.is_(True),
            Transaction.status == TxnStatus.ACTIVE,
            Transaction.deleted_at.is_(None),
        )
        .with_for_update()
    )
    if transaction is None:
        raise NotFoundError("Active document transaction not found")
    if await _has_active_merge(
        session, user_id=user.id, kind=MergeKind.DOCUMENT, record_id=document.id
    ) or await _transaction_merge_locked(session, user.id, transaction):
        raise ConflictError("Undo applied merges before deleting this transaction")
    await _clear_pending_row_reviews(session, user_id=user.id, transaction=transaction)
    transaction.deleted_at = datetime.now(UTC)
    await session.commit()
    await session.refresh(transaction)
    return success(DocumentItemOut.model_validate(transaction))


@router.post(
    "/{document_id}/transactions/{transaction_id}/restore",
    summary="Restore a soft-deleted transaction row",
)
async def restore_document_transaction(
    document_id: uuid.UUID,
    transaction_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    document = await session.get(Document, document_id)
    if document is None or document.user_id != user.id:
        raise NotFoundError("Document not found")
    if document.deleted_at is not None:
        raise ConflictError("Restore the document before restoring its transactions")
    await _ensure_document_idle(session, document)
    transaction = await session.scalar(
        select(Transaction)
        .where(
            Transaction.id == transaction_id,
            Transaction.user_id == user.id,
            Transaction.document_id == document.id,
            Transaction.is_current.is_(True),
            Transaction.status == TxnStatus.ACTIVE,
            Transaction.deleted_at.is_not(None),
        )
        .with_for_update()
    )
    if transaction is None:
        raise NotFoundError("Deleted document transaction not found")
    if await _has_active_merge(
        session, user_id=user.id, kind=MergeKind.DOCUMENT, record_id=document.id
    ) or await _transaction_merge_locked(session, user.id, transaction):
        raise ConflictError("Undo applied merges before restoring this transaction")
    transaction.deleted_at = None
    await session.commit()
    await session.refresh(transaction)
    return success(DocumentItemOut.model_validate(transaction))


@router.delete("/{document_id}", summary="Soft-delete a document")
async def delete_document(
    document_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    document = await session.get(Document, document_id)
    if document is None or document.user_id != user.id:
        raise NotFoundError("Document not found")

    # Never hard-delete user data: reports and history keep working, and the
    # partial SHA-256 index allows re-uploading the same content later.
    if document.deleted_at is None:
        document.deleted_at = datetime.now(UTC)
        await session.execute(
            update(Document)
            .where(
                Document.user_id == user.id,
                Document.duplicate_of_document_id == document.id,
            )
            .values(duplicate_of_document_id=None)
        )
        await session.commit()
        await session.refresh(document)
    return success(DocumentOut.model_validate(document))


@router.post(
    "/{document_id}/reprocess",
    summary="Re-extract a document",
    description=(
        "Queues a reprocessing run. Historical rows are kept but marked "
        "non-current. Undo any applied merges first so the rewrite cannot "
        "orphan merged data."
    ),
)
async def reprocess_document(
    document_id: uuid.UUID,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    document = await session.get(Document, document_id)
    if document is None or document.user_id != user.id:
        raise NotFoundError("Document not found")
    if document.deleted_at is not None:
        raise ConflictError("Restore the document before reprocessing it")

    active_job = await session.scalar(
        select(Job.id)
        .where(
            Job.document_id == document.id,
            Job.job_type.in_([JobType.PROCESS_DOCUMENT, JobType.REPROCESS_DOCUMENT]),
            Job.status.in_([JobStatus.QUEUED, JobStatus.RUNNING]),
        )
        .limit(1)
    )
    if active_job is not None:
        raise ConflictError("A processing job is already active for this document")

    if await document_has_applied_merges(session, user.id, document.id):
        raise ConflictError("Undo applied merges before reprocessing this document")

    job = enqueue(
        session,
        user_id=user.id,
        job_type=JobType.REPROCESS_DOCUMENT,
        document_id=document.id,
        max_attempts=request.app.state.settings.job_max_attempts,
    )
    await session.commit()
    await session.refresh(job)
    return success(ReprocessOut(document_id=document.id, job_id=job.id, status=job.status))
