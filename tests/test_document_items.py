"""Document item detail and correction endpoints."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.enums import DocumentStatus
from app.dedupe.fingerprint import transaction_fingerprint
from app.main import create_app
from app.models import Document, Item, Transaction, User


async def test_document_detail_and_item_edit(
    session: AsyncSession,
    test_settings: Settings,
) -> None:
    user = await session.get(User, test_settings.public_user_id)
    assert user is not None
    item = Item(
        user_id=user.id,
        canonical_name="Unknown product",
        normalized_name="unknown product",
    )
    document = Document(
        user_id=user.id,
        original_filename="receipt.pdf",
        mime_type="application/pdf",
        size_bytes=1,
        sha256="a" * 64,
        status=DocumentStatus.DONE,
    )
    session.add_all([item, document])
    await session.flush()
    transaction = Transaction(
        user_id=user.id,
        document_id=document.id,
        line_no=0,
        item_name="Unknown product",
        normalized_name="unknown product",
        item_id=item.id,
        quantity=Decimal("2"),
        unit_price=Decimal("10.00"),
        line_total=Decimal("20.00"),
        direction="bought",
        txn_date=date(2026, 12, 6),
        date_source="extracted",
        currency="NPR",
        confidence=0.8,
        fingerprint=transaction_fingerprint(
            user_id=user.id,
            normalized_name="unknown product",
            txn_date=date(2026, 12, 6),
            line_total=Decimal("20.00"),
            quantity=Decimal("2"),
            direction="bought",
            external_ref=None,
        ),
    )
    session.add(transaction)
    await session.commit()

    with TestClient(create_app(test_settings)) as client:
        sources = client.get(
            "/api/v1/documents/source-records",
            params=[
                ("transaction_id", str(transaction.id)),
                ("document_id", str(document.id)),
            ],
        )
        assert sources.status_code == 200, sources.text
        assert sources.json()["data"]["documents"][0]["id"] == str(document.id)
        assert sources.json()["data"]["transactions"][0]["document_name"] == "receipt.pdf"

        grouped_documents = client.get(
            "/api/v1/documents",
            params={"include_transactions": True, "page": 1, "page_size": 100},
        )
        assert grouped_documents.status_code == 200, grouped_documents.text
        document_group = grouped_documents.json()["data"][0]
        assert document_group["id"] == str(document.id)
        assert document_group["transactions"][0]["id"] == str(transaction.id)

        detail = client.get(f"/api/v1/documents/{document.id}")
        assert detail.status_code == 200
        row = detail.json()["data"]["transactions"][0]
        assert row["item_name"] == "Unknown product"
        assert row["unit_price"] == "10.00"
        assert row["line_total"] == "20.00"

        updated = client.patch(
            f"/api/v1/documents/{document.id}/transactions/{transaction.id}",
            json={
                "item_name": "Coffee",
                "quantity": "3",
                "unit_price": "4.50",
                "line_total": "13.50",
            },
        )
        assert updated.status_code == 200, updated.text
        data = updated.json()["data"]
        assert data["item_name"] == "Coffee"
        assert data["quantity"] == "3.000"
        assert data["unit_price"] == "4.50"
        assert data["line_total"] == "13.50"

        review = client.patch(
            f"/api/v1/documents/{document.id}/transactions/{transaction.id}/review",
            json={"needs_review": True},
        )
        assert review.status_code == 200, review.text
        assert review.json()["data"]["needs_review"] is True

        canonical_items = client.get("/api/v1/items", params={"q": "Coffee"})
        assert canonical_items.status_code == 200
        item_id = canonical_items.json()["data"][0]["id"]
        item_detail = client.get(f"/api/v1/items/{item_id}")
        assert item_detail.status_code == 200, item_detail.text
        source_row = item_detail.json()["data"]["transactions"][0]
        assert source_row["document_id"] == str(document.id)
        assert source_row["document_filename"] == "receipt.pdf"
        assert source_row["unit_price"] == "4.50"

        deleted = client.delete(
            f"/api/v1/documents/{document.id}/transactions/{transaction.id}"
        )
        assert deleted.status_code == 200, deleted.text
        assert deleted.json()["data"]["deleted_at"] is not None
        assert client.get(f"/api/v1/documents/{document.id}").json()["data"]["transactions"] == []
        assert client.get("/api/v1/items", params={"q": "Coffee"}).json()["data"]

        with_deleted = client.get(
            f"/api/v1/documents/{document.id}",
            params={"include_deleted_items": True},
        )
        assert with_deleted.status_code == 200
        deleted_row = with_deleted.json()["data"]["transactions"][0]
        assert deleted_row["deleted_at"] is not None
        assert deleted_row["needs_review"] is True

        restored = client.post(
            f"/api/v1/documents/{document.id}/transactions/{transaction.id}/restore"
        )
        assert restored.status_code == 200, restored.text
        assert restored.json()["data"]["deleted_at"] is None
        restored_detail = client.get(f"/api/v1/documents/{document.id}").json()["data"]
        assert len(restored_detail["transactions"]) == 1

        deleted_document = client.delete(f"/api/v1/documents/{document.id}")
        assert deleted_document.status_code == 200, deleted_document.text
        assert client.get("/api/v1/items", params={"q": "Coffee"}).json()["data"] == []
        assert client.get(f"/api/v1/items/{item_id}").status_code == 404
