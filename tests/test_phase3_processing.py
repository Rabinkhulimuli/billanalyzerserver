"""Phase 3: extraction persistence and the document processing handler."""

from __future__ import annotations

import hashlib
import uuid
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.enums import DocumentStatus, ExtractionStatus, JobStatus, JobType, StorageProvider
from app.extractors.types import RawExtraction, RawRow
from app.models import Document, ExtractionRun, Item, Job, Transaction, User
from app.services.jobs import claim_job
from app.services.processing import process_document
from app.workers.runner import execute_job

SALES_CSV = (
    b"date,item,qty,rate,amount,direction\n"
    b"2081-04-15,Coca Cola 500 ML,2,50,100,sold\n"
    b"2081-04-15,Sugar 1 KG,1,120,120,sold\n"
)


@pytest.fixture()
def processing_app(test_settings: Settings) -> SimpleNamespace:
    root = Path(test_settings.storage_path)
    root.mkdir(parents=True, exist_ok=True)
    return SimpleNamespace(state=SimpleNamespace(settings=test_settings, storage_root=root))


async def seed_document(
    session: AsyncSession,
    settings: Settings,
    *,
    content: bytes,
    filename: str = "sales.csv",
    mime_type: str = "text/csv",
    suffix: str = ".csv",
) -> tuple[Document, Job]:
    user = await session.get(User, settings.public_user_id)
    assert user is not None
    relative = f"{user.id}/{uuid.uuid4().hex}{suffix}"
    path = Path(settings.storage_path) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)

    document = Document(
        user_id=user.id,
        original_filename=filename,
        stored_path=relative,
        mime_type=mime_type,
        size_bytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
        status=DocumentStatus.UPLOADED,
    )
    session.add(document)
    await session.flush()

    job = Job(
        user_id=user.id,
        document_id=document.id,
        job_type=JobType.PROCESS_DOCUMENT,
        status=JobStatus.QUEUED,
        max_attempts=3,
    )
    session.add(job)
    await session.commit()
    return document, job


async def test_worker_extracts_normalizes_and_completes(
    session: AsyncSession, test_settings: Settings, processing_app: SimpleNamespace
) -> None:
    document, _job = await seed_document(session, test_settings, content=SALES_CSV)

    job = await claim_job(session, "test-worker")
    assert job is not None
    await execute_job(processing_app, session, job)
    await session.refresh(job)
    assert job.status == JobStatus.DONE

    transactions = (
        await session.scalars(
            select(Transaction)
            .where(Transaction.document_id == document.id)
            .order_by(Transaction.line_no)
        )
    ).all()
    assert len(transactions) == 2
    first = transactions[0]
    assert first.normalized_name == "coca cola 500ml"
    assert first.line_total == Decimal("100.00")
    assert first.direction == "sold"
    assert first.txn_date == date(2024, 7, 30)
    assert first.source_date_system == "bs"
    assert first.is_current is True
    assert first.fingerprint
    assert first.item_id is not None

    await session.refresh(document)
    assert document.status == DocumentStatus.DONE
    assert document.document_date == date(2024, 7, 30)
    assert document.document_total == Decimal("220.00")
    assert document.attempt_count == 1
    assert document.processed_at is not None
    assert document.error is None

    run = await session.scalar(
        select(ExtractionRun).where(ExtractionRun.document_id == document.id)
    )
    assert run is not None
    assert run.status == ExtractionStatus.SUCCEEDED
    assert run.raw_output is not None

    item_count = await session.scalar(
        select(func.count()).select_from(Item).where(Item.user_id == document.user_id)
    )
    assert item_count == 2


async def test_failure_marks_document_and_run_failed(
    session: AsyncSession, test_settings: Settings, processing_app: SimpleNamespace
) -> None:
    document, _job = await seed_document(
        session,
        test_settings,
        content=b"\x00\x01\x02 definitely not a spreadsheet",
    )

    job = await claim_job(session, "test-worker")
    assert job is not None
    await execute_job(processing_app, session, job)
    await session.refresh(job)

    # Attempt 1 of 3: the job is retried with backoff, not dead.
    assert job.status == JobStatus.QUEUED
    assert job.attempts == 1
    assert job.last_error

    await session.refresh(document)
    assert document.status == DocumentStatus.FAILED
    assert document.error
    assert document.attempt_count == 1

    run = await session.scalar(
        select(ExtractionRun).where(ExtractionRun.document_id == document.id)
    )
    assert run is not None
    assert run.status == ExtractionStatus.FAILED
    assert run.error

    transaction_count = await session.scalar(
        select(func.count()).select_from(Transaction).where(Transaction.document_id == document.id)
    )
    assert transaction_count == 0


async def test_reprocessing_keeps_history_and_marks_old_rows(
    session: AsyncSession, test_settings: Settings, processing_app: SimpleNamespace
) -> None:
    document, job = await seed_document(session, test_settings, content=SALES_CSV)

    await process_document(processing_app, session, job)
    await process_document(processing_app, session, job)
    await session.refresh(document)

    assert document.status == DocumentStatus.DONE
    run_count = await session.scalar(
        select(func.count())
        .select_from(ExtractionRun)
        .where(ExtractionRun.document_id == document.id)
    )
    assert run_count == 2

    current = await session.scalar(
        select(func.count())
        .select_from(Transaction)
        .where(Transaction.document_id == document.id, Transaction.is_current.is_(True))
    )
    historical = await session.scalar(
        select(func.count())
        .select_from(Transaction)
        .where(Transaction.document_id == document.id, Transaction.is_current.is_(False))
    )
    assert current == 2
    assert historical == 2


async def test_cloudinary_source_is_downloaded_temporarily_for_processing(
    session: AsyncSession,
    test_settings: Settings,
    processing_app: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    document, job = await seed_document(session, test_settings, content=SALES_CSV)
    local_path = Path(test_settings.storage_path) / str(document.stored_path)
    local_path.unlink()
    temporary_source = tmp_path / "cloudinary-source.csv"
    temporary_source.write_bytes(SALES_CSV)

    document.storage_provider = StorageProvider.CLOUDINARY
    document.stored_path = None
    document.cloudinary_public_id = "appanalytics/public-user/document"
    document.cloudinary_resource_type = "raw"
    document.cloudinary_format = "csv"
    await session.commit()

    monkeypatch.setattr(
        "app.services.processing.download_asset",
        lambda **_kwargs: temporary_source,
    )

    await process_document(processing_app, session, job)

    await session.refresh(document)
    assert document.status == DocumentStatus.DONE
    assert temporary_source.exists() is False


async def test_soft_deleted_documents_are_skipped(
    session: AsyncSession, test_settings: Settings, processing_app: SimpleNamespace
) -> None:
    from datetime import UTC, datetime

    document, job = await seed_document(session, test_settings, content=SALES_CSV)
    document.deleted_at = datetime.now(UTC)
    document.status = DocumentStatus.UPLOADED
    await session.commit()

    await process_document(processing_app, session, job)
    await session.refresh(document)

    assert document.status == DocumentStatus.UPLOADED
    run_count = await session.scalar(
        select(func.count())
        .select_from(ExtractionRun)
        .where(ExtractionRun.document_id == document.id)
    )
    assert run_count == 0


async def test_reference_duplicates_are_confirmed_after_processing(
    client: TestClient,
    session: AsyncSession,
    test_settings: Settings,
    processing_app: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class ReferenceExtractor:
        def extract(self, path: Path, _context: object) -> RawExtraction:
            vendor, external_ref = path.read_text().split("|")
            return RawExtraction(
                extractor_name="reference-test",
                kind="csv",
                rows=[
                    RawRow(
                        line_no=0,
                        values={
                            "item_name": "Widget",
                            "quantity": "1",
                            "line_total": "10",
                            "direction": "bought",
                        },
                        confidence=1.0,
                    )
                ],
                metadata={"vendor": vendor, "external_ref": external_ref},
            )

    monkeypatch.setattr(
        "app.services.processing.build_extractor",
        lambda *_args: ReferenceExtractor(),
    )
    first, first_job = await seed_document(
        session, test_settings, content=b"Store One|INV-41", filename="first.csv"
    )
    second, second_job = await seed_document(
        session, test_settings, content=b" store one | inv-41 ", filename="second.csv"
    )
    different_vendor, different_vendor_job = await seed_document(
        session, test_settings, content=b"Store Two|INV-41", filename="different.csv"
    )
    third, third_job = await seed_document(
        session, test_settings, content=b"STORE ONE|INV-41", filename="third.csv"
    )

    for job in (first_job, second_job, different_vendor_job, third_job):
        await process_document(processing_app, session, job)
        job.status = JobStatus.DONE
    await session.commit()

    await session.refresh(second)
    await session.refresh(different_vendor)
    await session.refresh(third)
    assert second.duplicate_of_document_id == first.id
    assert different_vendor.duplicate_of_document_id is None
    assert third.duplicate_of_document_id == first.id
    detail = client.get(f"/api/v1/documents/{second.id}").json()["data"]
    assert detail["duplicate_of_document_id"] == str(first.id)

    replacement = client.post(
        f"/api/v1/documents/{second.id}/resolve-duplicate",
        json={"action": "replace"},
    )
    assert replacement.status_code == 200, replacement.text
    assert replacement.json()["data"]["resolution"] == "replaced"
    assert replacement.json()["data"]["existing_document_id"] == str(first.id)

    await session.refresh(first)
    await session.refresh(second)
    await session.refresh(third)
    assert first.deleted_at is not None
    assert second.deleted_at is None
    assert third.duplicate_of_document_id == second.id

    keep_both = client.post(
        f"/api/v1/documents/{third.id}/resolve-duplicate",
        json={"action": "keep_both"},
    )
    assert keep_both.status_code == 200, keep_both.text
    assert keep_both.json()["data"]["resolution"] == "kept_both"
    await session.refresh(third)
    assert third.duplicate_of_document_id is None
