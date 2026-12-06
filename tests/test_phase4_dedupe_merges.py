"""Phase 4/5: duplicate detection, merge suggestions, merges and aliases."""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.enums import DocumentStatus, JobStatus, JobType
from app.models import (
    Document,
    Item,
    ItemAlias,
    Job,
    MergeDismissal,
    MergeOperation,
    MergeSuggestion,
    Transaction,
    User,
)
from app.services.processing import process_document

FP_A = "a" * 40
FP_B = "b" * 40
FP_C = "c" * 40


async def _user(session: AsyncSession, settings: Settings) -> User:
    user = await session.get(User, settings.public_user_id)
    assert user is not None
    return user


async def create_document(
    session: AsyncSession,
    user: User,
    *,
    filename: str = "document.csv",
    phash: str | None = None,
) -> Document:
    document = Document(
        user_id=user.id,
        original_filename=filename,
        stored_path=f"{user.id}/{uuid.uuid4().hex}.csv",
        mime_type="text/csv",
        size_bytes=10,
        sha256=uuid.uuid4().hex + uuid.uuid4().hex,
        status=DocumentStatus.DONE,
        phash=phash,
    )
    session.add(document)
    await session.flush()
    return document


async def add_transaction(
    session: AsyncSession,
    user: User,
    document: Document,
    *,
    item_name: str = "Widget",
    normalized_name: str = "widget",
    fingerprint: str = FP_A,
    amount: Decimal = Decimal("100.00"),
    quantity: Decimal = Decimal("1.000"),
    txn_date: date = date(2024, 1, 1),
    direction: str = "sold",
    created_at: datetime = datetime(2024, 1, 1, 10, tzinfo=UTC),
    item_id: uuid.UUID | None = None,
) -> Transaction:
    transaction = Transaction(
        user_id=user.id,
        document_id=document.id,
        line_no=0,
        item_name=item_name,
        normalized_name=normalized_name,
        item_id=item_id,
        quantity=quantity,
        unit_price=amount,
        line_total=amount,
        direction=direction,
        txn_date=txn_date,
        date_source="extracted",
        currency="NPR",
        confidence=1.0,
        fingerprint=fingerprint,
        created_at=created_at,
    )
    session.add(transaction)
    await session.flush()
    return transaction


async def seed_pair(
    session: AsyncSession,
    user: User,
    *,
    item_name: str = "Widget",
    normalized_name: str = "widget",
    fingerprint: str = FP_A,
    amount: Decimal = Decimal("100.00"),
    quantity: Decimal = Decimal("1.000"),
) -> tuple[Document, Document, Transaction, Transaction]:
    first_doc = await create_document(session, user, filename="first.csv")
    second_doc = await create_document(session, user, filename="second.csv")
    first = await add_transaction(
        session,
        user,
        first_doc,
        item_name=item_name,
        normalized_name=normalized_name,
        fingerprint=fingerprint,
        amount=amount,
        quantity=quantity,
        created_at=datetime(2024, 1, 1, 10, tzinfo=UTC),
    )
    second = await add_transaction(
        session,
        user,
        second_doc,
        item_name=item_name,
        normalized_name=normalized_name,
        fingerprint=fingerprint,
        amount=amount,
        quantity=quantity,
        created_at=datetime(2024, 1, 1, 11, tzinfo=UTC),
    )
    return first_doc, second_doc, first, second


async def test_scan_creates_candidates_suggestions_and_preview(
    client: TestClient, session: AsyncSession, test_settings: Settings
) -> None:
    user = await _user(session, test_settings)
    await seed_pair(session, user)
    await session.commit()

    response = client.post("/api/v1/duplicates/scan")
    assert response.status_code == 200, response.text
    scan = response.json()["data"]
    assert scan["row_exact"] == 1
    assert scan["row_fuzzy"] == 0
    assert scan["suggestions"] == 1
    assert scan["document_candidates"] == 0

    candidates = client.get(
        "/api/v1/duplicates", params={"kind": "row_exact", "status": "pending"}
    ).json()["data"]
    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate["primary_id"]
    assert candidate["duplicate_id"]
    assert candidate["primary_id"] != candidate["duplicate_id"]

    suggestions = client.get(
        "/api/v1/merge-suggestions", params={"kind": "transaction", "status": "pending"}
    ).json()["data"]
    assert len(suggestions) == 1
    suggestion = suggestions[0]
    assert len(suggestion["member_ids"]) == 2
    assert suggestion["proposed_primary_id"] in suggestion["member_ids"]

    preview = client.get(f"/api/v1/merge-suggestions/{suggestion['id']}/preview").json()["data"]
    assert preview["kind"] == "transaction"
    assert preview["primary"]["id"] == str(suggestion["proposed_primary_id"])
    assert len(preview["members"]) == 2
    assert preview["conflicts"] == {}

    session.expire_all()
    possible = await session.scalar(
        select(func.count())
        .select_from(Transaction)
        .where(Transaction.dup_status == "possible_duplicate")
    )
    assert possible == 1

    # A second scan is idempotent: no duplicate candidates or suggestions.
    repeat = client.post("/api/v1/duplicates/scan").json()["data"]
    assert repeat["row_exact"] == 0
    assert repeat["suggestions"] == 0
    total_candidates = client.get("/api/v1/duplicates").json()["meta"]["pagination"]["total"]
    assert total_candidates == 1


async def test_fuzzy_candidates_require_similar_name_and_amount(
    client: TestClient, session: AsyncSession, test_settings: Settings
) -> None:
    user = await _user(session, test_settings)
    first_doc = await create_document(session, user, filename="a.csv")
    second_doc = await create_document(session, user, filename="b.csv")
    await add_transaction(
        session,
        user,
        first_doc,
        item_name="Coca Cola 500 ML",
        normalized_name="coca cola 500ml",
        fingerprint=FP_A,
    )
    await add_transaction(
        session,
        user,
        second_doc,
        item_name="Coca Cola 500 ml",
        normalized_name="coca cola 500 ml",
        fingerprint=FP_B,
        created_at=datetime(2024, 1, 1, 11, tzinfo=UTC),
    )
    await session.commit()

    scan = client.post("/api/v1/duplicates/scan").json()["data"]
    assert scan["row_exact"] == 0
    assert scan["row_fuzzy"] == 1
    assert scan["suggestions"] == 1

    fuzzy = client.get("/api/v1/duplicates", params={"kind": "row_fuzzy"}).json()["data"]
    assert len(fuzzy) == 1
    assert "name_similarity" in fuzzy[0]["details"]


async def test_rejected_candidate_is_remembered_forever(
    client: TestClient, session: AsyncSession, test_settings: Settings
) -> None:
    user = await _user(session, test_settings)
    await seed_pair(session, user)
    await session.commit()
    client.post("/api/v1/duplicates/scan")

    candidate = client.get("/api/v1/duplicates", params={"kind": "row_exact"}).json()["data"][0]
    rejected = client.patch(f"/api/v1/duplicates/{candidate['id']}", json={"status": "rejected"})
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["data"]["status"] == "rejected"

    session.expire_all()
    dismissals = await session.scalar(select(func.count()).select_from(MergeDismissal))
    assert dismissals == 1
    unique = await session.scalar(
        select(func.count()).select_from(Transaction).where(Transaction.dup_status == "unique")
    )
    assert unique == 2

    repeat = client.post("/api/v1/duplicates/scan").json()["data"]
    assert repeat["row_exact"] == 0
    assert repeat["suggestions"] == 0

    pending = client.get("/api/v1/duplicates", params={"status": "pending"}).json()
    assert pending["meta"]["pagination"]["total"] == 0
    suggestions = client.get("/api/v1/merge-suggestions", params={"status": "pending"}).json()
    assert suggestions["meta"]["pagination"]["total"] == 0
    assert (
        client.get("/api/v1/merge-suggestions", params={"status": "dismissed"}).json()["meta"][
            "pagination"
        ]["total"]
        == 1
    )


async def test_apply_combines_quantities_and_undo_restores(
    client: TestClient, session: AsyncSession, test_settings: Settings
) -> None:
    user = await _user(session, test_settings)
    await seed_pair(session, user)
    await session.commit()
    client.post("/api/v1/duplicates/scan")
    suggestion = client.get("/api/v1/merge-suggestions", params={"kind": "transaction"}).json()[
        "data"
    ][0]

    applied = client.post(
        f"/api/v1/merge-suggestions/{suggestion['id']}/apply",
        json={"combine_quantities": True},
    )
    assert applied.status_code == 200, applied.text
    operation = applied.json()["data"]
    assert operation["kind"] == "transaction"
    assert operation["undone_at"] is None

    primary_id = uuid.UUID(suggestion["proposed_primary_id"])
    member_id = next(
        uuid.UUID(member)
        for member in suggestion["member_ids"]
        if member != suggestion["proposed_primary_id"]
    )
    session.expire_all()
    primary = await session.get(Transaction, primary_id)
    member = await session.get(Transaction, member_id)
    assert primary is not None and member is not None
    assert primary.quantity == Decimal("2.000")
    assert member.status == "merged"
    assert member.merged_into_id == primary_id
    assert member.dup_status == "confirmed_duplicate"

    suggestion_after = client.get(f"/api/v1/merge-suggestions/{suggestion['id']}").json()["data"]
    assert suggestion_after["status"] == "applied"

    undone = client.post(f"/api/v1/merge-operations/{operation['id']}/undo")
    assert undone.status_code == 200, undone.text
    assert undone.json()["data"]["undone_at"] is not None

    session.expire_all()
    primary = await session.get(Transaction, primary_id)
    member = await session.get(Transaction, member_id)
    assert primary is not None and member is not None
    assert primary.quantity == Decimal("1.000")
    assert member.status == "active"
    assert member.merged_into_id is None
    suggestion_after = client.get(f"/api/v1/merge-suggestions/{suggestion['id']}").json()["data"]
    assert suggestion_after["status"] == "undone"


async def test_bulk_apply_is_atomic(
    client: TestClient, session: AsyncSession, test_settings: Settings
) -> None:
    user = await _user(session, test_settings)
    await seed_pair(session, user, item_name="Widget", normalized_name="widget", fingerprint=FP_A)
    await seed_pair(
        session,
        user,
        item_name="Gadget",
        normalized_name="gadget",
        fingerprint=FP_C,
        amount=Decimal("50.00"),
    )
    await session.commit()
    client.post("/api/v1/duplicates/scan")
    suggestions = client.get("/api/v1/merge-suggestions").json()["data"]
    assert len(suggestions) == 2
    first = suggestions[0]["id"]

    response = client.post(
        "/api/v1/merge-suggestions/bulk-apply",
        json={"suggestion_ids": [first, str(uuid.uuid4())]},
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"

    session.expire_all()
    operations = await session.scalar(select(func.count()).select_from(MergeOperation))
    assert operations == 0
    merged = await session.scalar(
        select(func.count()).select_from(Transaction).where(Transaction.status == "merged")
    )
    assert merged == 0
    pending = await session.scalar(
        select(func.count()).select_from(MergeSuggestion).where(MergeSuggestion.status == "pending")
    )
    assert pending == 2


async def test_manual_transaction_merge_applies_overrides_and_undo(
    client: TestClient, session: AsyncSession, test_settings: Settings
) -> None:
    user = await _user(session, test_settings)
    _first_doc, _second_doc, first, second = await seed_pair(session, user)
    first_id, second_id = first.id, second.id
    await session.commit()

    applied = client.post(
        "/api/v1/merges",
        json={
            "kind": "transaction",
            "primary_id": str(first_id),
            "member_ids": [str(second_id)],
            "field_overrides": {"line_total": "250.00", "item_name": "Merged Widget"},
        },
    )
    assert applied.status_code == 200, applied.text
    operation = applied.json()["data"]

    session.expire_all()
    primary = await session.get(Transaction, first_id)
    member = await session.get(Transaction, second_id)
    assert primary is not None and member is not None
    assert primary.line_total == Decimal("250.00")
    assert primary.item_name == "Merged Widget"
    assert primary.normalized_name == "merged widget"
    assert member.status == "merged"

    undone = client.post(f"/api/v1/merge-operations/{operation['id']}/undo")
    assert undone.status_code == 200
    session.expire_all()
    primary = await session.get(Transaction, first_id)
    member = await session.get(Transaction, second_id)
    assert primary is not None and member is not None
    assert primary.line_total == Decimal("100.00")
    assert primary.item_name == "Widget"
    assert primary.normalized_name == "widget"
    assert member.status == "active"


async def test_document_merge_is_soft_and_undoable(
    client: TestClient, session: AsyncSession, test_settings: Settings
) -> None:
    user = await _user(session, test_settings)
    first_doc = await create_document(session, user, filename="first.pdf")
    second_doc = await create_document(session, user, filename="second.pdf")
    await add_transaction(session, user, first_doc, fingerprint=FP_A)
    member_txn = await add_transaction(
        session,
        user,
        second_doc,
        fingerprint=FP_B,
        created_at=datetime(2024, 1, 1, 11, tzinfo=UTC),
    )
    first_id, second_id, txn_id = first_doc.id, second_doc.id, member_txn.id
    await session.commit()

    applied = client.post(
        "/api/v1/merges",
        json={
            "kind": "document",
            "primary_id": str(first_id),
            "member_ids": [str(second_id)],
            "field_overrides": {"vendor": "Merged Vendor"},
        },
    )
    assert applied.status_code == 200, applied.text
    operation = applied.json()["data"]

    listed = client.get("/api/v1/documents").json()["data"]
    assert len(listed) == 1
    session.expire_all()
    primary = await session.get(Document, first_id)
    member = await session.get(Document, second_id)
    member_txn = await session.get(Transaction, txn_id)
    assert primary is not None and primary.vendor == "Merged Vendor"
    assert member is not None and member.deleted_at is not None
    assert member.merged_into_id == first_id
    assert member_txn is not None and member_txn.dup_status == "confirmed_duplicate"

    undone = client.post(f"/api/v1/merge-operations/{operation['id']}/undo")
    assert undone.status_code == 200
    session.expire_all()
    primary = await session.get(Document, first_id)
    member = await session.get(Document, second_id)
    member_txn = await session.get(Transaction, txn_id)
    assert primary is not None and primary.vendor is None
    assert member is not None and member.deleted_at is None
    assert member.merged_into_id is None
    assert member_txn is not None and member_txn.dup_status == "unique"


async def test_item_merge_repoints_transactions_and_undo(
    client: TestClient, session: AsyncSession, test_settings: Settings
) -> None:
    user = await _user(session, test_settings)
    user_id = user.id
    document = await create_document(session, user)
    primary = Item(
        user_id=user.id,
        canonical_name="Coca Cola",
        normalized_name="coca cola",
    )
    duplicate = Item(
        user_id=user.id,
        canonical_name="Coke",
        normalized_name="coke",
    )
    session.add_all([primary, duplicate])
    await session.flush()
    transaction = await add_transaction(session, user, document, item_id=duplicate.id)
    primary_id, duplicate_id, transaction_id = primary.id, duplicate.id, transaction.id
    await session.commit()

    applied = client.post(
        "/api/v1/merges",
        json={
            "kind": "item",
            "primary_id": str(primary_id),
            "member_ids": [str(duplicate_id)],
            "field_overrides": {"canonical_name": "Coca Cola Classic"},
        },
    )
    assert applied.status_code == 200, applied.text
    operation = applied.json()["data"]

    session.expire_all()
    assert await session.get(Item, duplicate_id) is None
    primary = await session.get(Item, primary_id)
    transaction = await session.get(Transaction, transaction_id)
    assert primary is not None
    assert primary.canonical_name == "Coca Cola Classic"
    assert transaction is not None and transaction.item_id == primary_id
    alias = await session.scalar(
        select(ItemAlias).where(ItemAlias.user_id == user_id, ItemAlias.item_id == primary_id)
    )
    assert alias is not None and alias.alias_normalized == "coke"

    undone = client.post(f"/api/v1/merge-operations/{operation['id']}/undo")
    assert undone.status_code == 200
    session.expire_all()
    restored = await session.get(Item, duplicate_id)
    primary = await session.get(Item, primary_id)
    transaction = await session.get(Transaction, transaction_id)
    assert restored is not None and restored.normalized_name == "coke"
    assert primary is not None and primary.canonical_name == "Coca Cola"
    assert transaction is not None and transaction.item_id == restored.id
    alias = await session.scalar(
        select(ItemAlias).where(ItemAlias.user_id == user_id, ItemAlias.alias_normalized == "coke")
    )
    assert alias is None


async def test_item_alias_crud(
    client: TestClient, session: AsyncSession, test_settings: Settings
) -> None:
    user = await _user(session, test_settings)
    item = Item(
        user_id=user.id, canonical_name="Coca Cola 500 ML", normalized_name="coca cola 500ml"
    )
    other = Item(user_id=user.id, canonical_name="Pepsi 500 ML", normalized_name="pepsi 500ml")
    session.add_all([item, other])
    await session.commit()

    created = client.post(f"/api/v1/items/{item.id}/aliases", json={"alias": "Coke 500 ML"})
    assert created.status_code == 200, created.text
    alias = created.json()["data"]
    assert alias["alias_normalized"] == "coke 500ml"
    assert alias["item_id"] == str(item.id)

    listed = client.get(f"/api/v1/items/{item.id}/aliases").json()["data"]
    assert len(listed) == 1

    search = client.get("/api/v1/items", params={"q": "coke"}).json()["data"]
    assert [row["id"] for row in search] == [str(item.id)]

    detail = client.get(f"/api/v1/items/{item.id}").json()["data"]
    assert detail["aliases"][0]["id"] == alias["id"]

    other_alias = client.post(f"/api/v1/items/{other.id}/aliases", json={"alias": "Pepsi Cola"})
    assert other_alias.status_code == 200
    conflict = client.post(f"/api/v1/items/{item.id}/aliases", json={"alias": "Pepsi Cola"})
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "conflict"

    deleted = client.delete(f"/api/v1/items/{item.id}/aliases/{alias['id']}")
    assert deleted.status_code == 200
    assert client.get(f"/api/v1/items/{item.id}/aliases").json()["data"] == []


async def test_reprocess_is_blocked_until_merges_are_undone(
    client: TestClient, session: AsyncSession, test_settings: Settings
) -> None:
    user = await _user(session, test_settings)
    document, _second_doc, first, second = await seed_pair(session, user)
    document_id = document.id
    await session.commit()

    applied = client.post(
        "/api/v1/merges",
        json={
            "kind": "transaction",
            "primary_id": str(first.id),
            "member_ids": [str(second.id)],
        },
    )
    assert applied.status_code == 200
    operation = applied.json()["data"]

    blocked = client.post(f"/api/v1/documents/{document_id}/reprocess")
    assert blocked.status_code == 409
    assert "merge" in blocked.json()["error"]["message"].lower()

    undone = client.post(f"/api/v1/merge-operations/{operation['id']}/undo")
    assert undone.status_code == 200

    queued = client.post(f"/api/v1/documents/{document_id}/reprocess")
    assert queued.status_code == 200, queued.text
    assert queued.json()["data"]["status"] == "queued"
    session.expire_all()
    job = await session.scalar(
        select(Job).where(
            Job.document_id == document_id, Job.job_type == JobType.REPROCESS_DOCUMENT
        )
    )
    assert job is not None and job.status == JobStatus.QUEUED


async def test_exact_auto_merge_applies_when_enabled(
    client: TestClient, session: AsyncSession, test_settings: Settings
) -> None:
    user = await _user(session, test_settings)
    await seed_pair(session, user)
    await session.commit()

    enabled = client.patch("/api/v1/settings", json={"auto_merge_exact": True})
    assert enabled.status_code == 200

    scan = client.post("/api/v1/duplicates/scan").json()["data"]
    assert scan["suggestions"] == 1
    assert scan["auto_merged"] == 1

    session.expire_all()
    merged = await session.scalar(
        select(func.count()).select_from(Transaction).where(Transaction.status == "merged")
    )
    assert merged == 1
    suggestion = await session.scalar(select(MergeSuggestion))
    assert suggestion is not None and suggestion.status == "applied"


async def test_alias_resolution_links_new_transactions(
    session: AsyncSession, test_settings: Settings
) -> None:
    user = await _user(session, test_settings)
    user_id = user.id
    item = Item(
        user_id=user_id,
        canonical_name="Coca Cola 500 ML",
        normalized_name="coca cola 500ml",
    )
    session.add(item)
    await session.flush()
    item_id = item.id
    session.add(ItemAlias(user_id=user_id, alias_normalized="coke 500ml", item_id=item_id))
    await session.commit()

    root = Path(test_settings.storage_path)
    await asyncio.to_thread(root.mkdir, parents=True, exist_ok=True)
    relative = f"{user_id}/{uuid.uuid4().hex}.csv"
    path = root / relative
    await asyncio.to_thread(path.parent.mkdir, parents=True, exist_ok=True)
    content = b"date,item,qty,rate,amount,direction\n2081-04-15,Coke 500 ML,1,80,80,sold\n"
    await asyncio.to_thread(path.write_bytes, content)

    document = Document(
        user_id=user_id,
        original_filename="sales.csv",
        stored_path=relative,
        mime_type="text/csv",
        size_bytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
        status=DocumentStatus.UPLOADED,
    )
    session.add(document)
    await session.flush()
    document_id = document.id
    job = Job(
        user_id=user_id,
        document_id=document_id,
        job_type=JobType.PROCESS_DOCUMENT,
        status=JobStatus.QUEUED,
        max_attempts=3,
    )
    session.add(job)
    await session.commit()

    app = SimpleNamespace(state=SimpleNamespace(settings=test_settings, storage_root=root))
    await process_document(app, session, job)  # type: ignore[arg-type]

    session.expire_all()
    transaction = await session.scalar(
        select(Transaction).where(Transaction.document_id == document_id)
    )
    assert transaction is not None
    assert transaction.item_id == item_id
    assert transaction.normalized_name == "coca cola 500ml"
    item_count = await session.scalar(
        select(func.count()).select_from(Item).where(Item.user_id == user_id)
    )
    assert item_count == 1
