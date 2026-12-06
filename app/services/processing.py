"""Document processing: extract, normalize and persist transactions.

The worker handler is intentionally thin: it prepares an ``ExtractionRun``,
delegates the CPU/IO-heavy extraction to a thread, then persists the normalized
rows. Failures are recorded on both the run and the document before the error is
rethrown so the job queue can retry with backoff.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from fastapi import FastAPI
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.enums import DocumentStatus, ExtractionStatus, StorageProvider
from app.core.exceptions import CloudinaryStorageError, ProcessingError
from app.extractors.base import Extractor
from app.extractors.registry import build_extractor
from app.extractors.types import ExtractorContext, RawExtraction
from app.models import (
    Document,
    ExtractionRun,
    Item,
    ItemAlias,
    Job,
    Transaction,
    UploadBatch,
    User,
)
from app.normalizers.aliases import AliasMap, AliasTarget
from app.normalizers.dates import parse_date
from app.normalizers.items import find_unit_token
from app.normalizers.money import parse_money, quantize_money
from app.normalizers.transactions import (
    NormalizationOptions,
    NormalizedTransaction,
    normalize_extraction,
)
from app.services.cloudinary_storage import download_asset
from app.utils.files import resolve_storage_path
from app.utils.text import clean_text

logger = logging.getLogger(__name__)


def _extractor_context(settings: Settings) -> ExtractorContext:
    return ExtractorContext(
        ocr_lang=settings.ocr_lang,
        tesseract_cmd=settings.tesseract_cmd,
        poppler_path=settings.poppler_path,
        max_ocr_pages=settings.max_ocr_pages,
        ai_extraction_enabled=settings.ai_extraction_enabled,
        openai_api_key=settings.openai_api_key,
        openai_model=settings.openai_model,
    )


async def load_alias_map(session: AsyncSession, user_id: uuid.UUID) -> AliasMap:
    """Build ``normalized/alias -> canonical item`` for the normalizer."""
    mapping: dict[str, AliasTarget] = {}

    items = (
        await session.execute(select(Item.id, Item.normalized_name).where(Item.user_id == user_id))
    ).all()
    for item_id, normalized_name in items:
        mapping[normalized_name] = AliasTarget(normalized_name, item_id)

    aliases = (
        await session.execute(
            select(ItemAlias.alias_normalized, Item.normalized_name, Item.id)
            .join(Item, Item.id == ItemAlias.item_id)
            .where(ItemAlias.user_id == user_id)
        )
    ).all()
    for alias_normalized, normalized_name, item_id in aliases:
        mapping[alias_normalized] = AliasTarget(normalized_name, item_id)
    return mapping


async def _link_items(
    session: AsyncSession,
    user_id: uuid.UUID,
    transactions: list[NormalizedTransaction],
    aliases: AliasMap,
) -> None:
    """Attach every transaction to a canonical item, creating new items."""
    resolved: dict[str, uuid.UUID] = {}
    for txn in transactions:
        if txn.normalized_name and txn.item_id is not None:
            resolved[txn.normalized_name] = txn.item_id

    pending: dict[str, Item] = {}
    for txn in transactions:
        name = txn.normalized_name
        if not name or name in resolved or name in pending:
            continue
        target = aliases.get(name)
        if target is not None and target.item_id is not None:
            resolved[name] = target.item_id
            continue
        unit = find_unit_token(txn.item_name)
        pending[name] = Item(
            user_id=user_id,
            canonical_name=txn.item_name or name,
            normalized_name=name,
            unit_token=unit.token if unit else None,
        )

    if pending:
        session.add_all(pending.values())
        await session.flush()
        for name, item in pending.items():
            resolved[name] = item.id

    for txn in transactions:
        if txn.item_id is None and txn.normalized_name:
            txn.item_id = resolved.get(txn.normalized_name)


def _metadata_date(value: object, *, hint: str, settings: Settings) -> date | None:
    if isinstance(value, date):
        return value
    if value in (None, ""):
        return None
    parsed = parse_date(
        str(value),
        hint=hint,
        day_first=settings.day_first_dates,
        enable_bs=settings.enable_bs_dates,
    )
    return parsed.value if parsed else None


def _document_total(
    raw: RawExtraction, transactions: list[NormalizedTransaction]
) -> Decimal | None:
    total = parse_money(raw.metadata.get("document_total"))
    if total is not None:
        return total
    values = [txn.line_total for txn in transactions if txn.line_total is not None]
    if not values:
        return None
    return quantize_money(sum(values, Decimal("0.00")))


async def _find_reference_duplicate(
    session: AsyncSession, document: Document
) -> Document | None:
    vendor = clean_text(document.vendor).casefold()
    external_ref = clean_text(document.external_ref).casefold()
    if not vendor or not external_ref:
        return None

    return await session.scalar(
        select(Document)
        .where(
            Document.user_id == document.user_id,
            Document.id != document.id,
            Document.deleted_at.is_(None),
            Document.merged_into_id.is_(None),
            Document.duplicate_of_document_id.is_(None),
            func.lower(func.trim(Document.vendor)) == vendor,
            func.lower(func.trim(Document.external_ref)) == external_ref,
        )
        .order_by(Document.uploaded_at, Document.id)
        .limit(1)
    )


async def _extract_and_persist(
    session: AsyncSession,
    *,
    settings: Settings,
    storage_root: Path,
    document: Document,
    run: ExtractionRun,
    extractor: Extractor,
    context: ExtractorContext,
) -> None:
    temporary_path: Path | None = None
    if document.storage_provider == StorageProvider.CLOUDINARY:
        if (
            not document.cloudinary_public_id
            or not document.cloudinary_resource_type
        ):
            raise ProcessingError("Document is missing its Cloudinary asset reference")
        try:
            temporary_path = await asyncio.to_thread(
                download_asset,
                settings=settings,
                public_id=document.cloudinary_public_id,
                resource_type=document.cloudinary_resource_type,
                file_format=document.cloudinary_format,
                mime_type=document.mime_type,
                expected_size=document.size_bytes,
                expected_sha256=document.sha256,
            )
        except CloudinaryStorageError as exc:
            raise ProcessingError(str(exc)) from exc
        path = temporary_path
    elif document.storage_provider == StorageProvider.LOCAL:
        if not document.stored_path:
            raise ProcessingError("Document is missing its local storage path")
        path = resolve_storage_path(storage_root, document.stored_path)
        if not path.is_file():
            raise ProcessingError("Stored file is missing from disk")
    else:
        raise ProcessingError(f"Unsupported storage provider: {document.storage_provider}")

    try:
        raw = await asyncio.to_thread(extractor.extract, path, context)
    finally:
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                logger.exception("Could not remove temporary Cloudinary download")

    vendor_ref = clean_text(raw.metadata.get("vendor"))
    external_ref = clean_text(raw.metadata.get("external_ref"))
    if vendor_ref and external_ref:
        # Acquire this before inserting rows/items to serialize concurrent
        # reference checks without upgrading locks held by their foreign keys.
        await session.execute(
            select(User.id).where(User.id == document.user_id).with_for_update()
        )

    batch = await session.get(UploadBatch, document.batch_id) if document.batch_id else None
    date_system = (
        batch.hint_date_system
        if batch is not None and batch.hint_date_system
        else settings.default_date_system
    )
    extracted_currency = clean_text(raw.metadata.get("currency")).upper()
    if len(extracted_currency) != 3 or not extracted_currency.isalpha():
        extracted_currency = ""
    metadata_date = _metadata_date(
        raw.metadata.get("document_date"), hint=date_system, settings=settings
    )
    document_date = metadata_date or document.document_date

    options = NormalizationOptions(
        user_id=document.user_id,
        hint_direction=batch.hint_direction if batch is not None else None,
        default_currency=(
            (batch.hint_currency if batch is not None else None)
            or extracted_currency
            or "NPR"
        ),
        document_date=document_date,
        hint_date=batch.hint_date if batch is not None else None,
        date_system=date_system,
        day_first=settings.day_first_dates,
        enable_bs=settings.enable_bs_dates,
        low_confidence=settings.low_confidence_threshold,
        amount_tolerance=settings.fuzzy_amount_tolerance,
    )
    aliases = await load_alias_map(session, document.user_id)
    normalized = normalize_extraction(raw, options, aliases)
    await _link_items(session, document.user_id, normalized, aliases)

    # Reprocessing keeps history: old rows remain but stop being "current".
    await session.execute(
        update(Transaction)
        .where(
            Transaction.document_id == document.id,
            Transaction.is_current.is_(True),
        )
        .values(is_current=False)
    )

    for line_no, txn in enumerate(normalized):
        session.add(
            Transaction(
                user_id=document.user_id,
                document_id=document.id,
                extraction_run_id=run.id,
                line_no=line_no,
                item_name=txn.item_name,
                normalized_name=txn.normalized_name,
                item_id=txn.item_id,
                quantity=txn.quantity,
                unit_price=txn.unit_price,
                line_total=txn.line_total,
                direction=txn.direction.value,
                txn_date=txn.txn_date,
                date_source=txn.date_source.value,
                source_date_text=txn.source_date_text,
                source_date_system=txn.source_date_system.value if txn.source_date_system else None,
                currency=txn.currency,
                external_ref=txn.external_ref,
                confidence=txn.confidence,
                needs_review=txn.needs_review,
                fingerprint=txn.fingerprint,
            )
        )

    now = datetime.now(UTC)
    document.status = (
        DocumentStatus.NEEDS_REVIEW
        if any(txn.needs_review for txn in normalized)
        else DocumentStatus.DONE
    )
    document.document_date = options.document_date
    document.document_total = _document_total(raw, normalized)
    document.vendor = clean_text(raw.metadata.get("vendor")) or None
    document.external_ref = clean_text(raw.metadata.get("external_ref")) or None
    document.duplicate_of_document_id = None
    duplicate_document = await _find_reference_duplicate(session, document)
    if duplicate_document is not None:
        document.duplicate_of_document_id = duplicate_document.id
        logger.info(
            "Bill reference duplicate found",
            extra={
                "document_id": str(document.id),
                "duplicate_of_document_id": str(duplicate_document.id),
            },
        )
    phash = raw.metadata.get("phash")
    if isinstance(phash, str) and phash:
        document.phash = phash
    document.error = None
    document.processed_at = now
    document.attempt_count += 1

    run.extractor_name = extractor.name
    run.status = ExtractionStatus.SUCCEEDED
    run.raw_output = raw.to_dict()
    run.error = None
    run.finished_at = now

    await session.commit()
    logger.info(
        "Document processed",
        extra={"document_id": str(document.id), "job_id": None},
    )


async def _record_failure(
    session: AsyncSession,
    *,
    document_id: uuid.UUID,
    run_id: uuid.UUID,
    error: BaseException,
) -> None:
    now = datetime.now(UTC)
    message = f"{error.__class__.__name__}: {error}"

    document = await session.get(Document, document_id)
    if document is not None:
        document.status = DocumentStatus.FAILED
        document.error = message[:2000]
        document.processed_at = now
        document.attempt_count += 1

    run = await session.get(ExtractionRun, run_id)
    if run is not None:
        run.status = ExtractionStatus.FAILED
        run.error = message[:4000]
        run.finished_at = now

    await session.commit()


async def process_document(app: FastAPI, session: AsyncSession, job: Job) -> None:
    """Worker handler for ``process_document`` / ``reprocess_document``."""
    if job.document_id is None:
        raise ProcessingError("Processing job has no document")

    document = await session.get(Document, job.document_id)
    if document is None:
        raise ProcessingError("Document no longer exists")
    if document.deleted_at is not None:
        logger.info(
            "Skipping soft-deleted document",
            extra={"document_id": str(document.id), "job_id": str(job.id)},
        )
        return

    settings: Settings = app.state.settings
    storage_root: Path = app.state.storage_root
    context = _extractor_context(settings)
    extractor = build_extractor(document.mime_type, context)

    document.status = DocumentStatus.PROCESSING
    document.error = None
    run = ExtractionRun(
        document_id=document.id,
        extractor_name=extractor.name,
        status=ExtractionStatus.RUNNING,
        started_at=datetime.now(UTC),
    )
    session.add(run)
    await session.commit()
    run_id = run.id

    try:
        await _extract_and_persist(
            session,
            settings=settings,
            storage_root=storage_root,
            document=document,
            run=run,
            extractor=extractor,
            context=context,
        )
    except Exception as exc:
        await session.rollback()
        await _record_failure(session, document_id=document.id, run_id=run_id, error=exc)
        logger.exception(
            "Document processing failed",
            extra={"document_id": str(document.id), "job_id": str(job.id)},
        )
        raise


__all__ = ["load_alias_map", "process_document"]
