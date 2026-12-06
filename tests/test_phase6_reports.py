"""Phase 6: monthly, yearly, item and ledger reports."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.enums import DocumentStatus, DupStatus, TxnStatus
from app.models import Document, Item, Transaction, UploadBatch, UploadBatchItem, User


async def _user(session: AsyncSession, settings: Settings) -> User:
    user = await session.get(User, settings.public_user_id)
    assert user is not None
    return user


async def create_document(
    session: AsyncSession,
    user: User,
    *,
    filename: str = "document.csv",
    deleted: bool = False,
) -> Document:
    document = Document(
        user_id=user.id,
        original_filename=filename,
        stored_path=f"{user.id}/{uuid.uuid4().hex}.csv",
        mime_type="text/csv",
        size_bytes=10,
        sha256=(uuid.uuid4().hex + uuid.uuid4().hex)[:64],
        status=DocumentStatus.DONE,
        deleted_at=datetime.now(UTC) if deleted else None,
    )
    session.add(document)
    await session.flush()
    return document


async def add_transaction(
    session: AsyncSession,
    user: User,
    document: Document,
    *,
    txn_date: date | None,
    direction: str,
    amount: Decimal,
    quantity: Decimal = Decimal("1"),
    item_name: str = "Widget",
    normalized_name: str = "widget",
    item_id: uuid.UUID | None = None,
    currency: str = "NPR",
    line_no: int = 0,
    dup_status: str = DupStatus.UNIQUE,
    status: str = TxnStatus.ACTIVE,
    merged_into_id: uuid.UUID | None = None,
    deleted: bool = False,
) -> Transaction:
    transaction = Transaction(
        user_id=user.id,
        document_id=document.id,
        line_no=line_no,
        item_name=item_name,
        normalized_name=normalized_name,
        item_id=item_id,
        quantity=quantity,
        unit_price=amount,
        line_total=amount,
        direction=direction,
        txn_date=txn_date,
        date_source="extracted" if txn_date else "missing",
        currency=currency,
        confidence=1.0,
        dup_status=dup_status,
        status=status,
        merged_into_id=merged_into_id,
        deleted_at=datetime.now(UTC) if deleted else None,
    )
    session.add(transaction)
    await session.flush()
    return transaction


async def seed_reports(session: AsyncSession, settings: Settings) -> dict[str, object]:
    user = await _user(session, settings)
    doc1 = await create_document(session, user, filename="january.csv")
    doc2 = await create_document(session, user, filename="february.csv")
    doc2.uploaded_at = datetime(2025, 1, 1, tzinfo=UTC)
    deleted_doc = await create_document(session, user, filename="deleted.csv", deleted=True)

    widget = Item(user_id=user.id, canonical_name="Widget", normalized_name="widget")
    material = Item(user_id=user.id, canonical_name="Material", normalized_name="material")
    session.add_all([widget, material])
    await session.flush()

    first = await add_transaction(
        session,
        user,
        doc1,
        txn_date=date(2024, 1, 5),
        direction="sold",
        amount=Decimal("100.00"),
        quantity=Decimal("2"),
        item_name="Widget",
        normalized_name="widget",
        item_id=widget.id,
        line_no=0,
    )
    await add_transaction(
        session,
        user,
        doc1,
        txn_date=date(2024, 1, 20),
        direction="bought",
        amount=Decimal("40.00"),
        quantity=Decimal("5"),
        item_name="Material",
        normalized_name="material",
        item_id=material.id,
        line_no=1,
    )
    await add_transaction(
        session,
        user,
        doc2,
        txn_date=date(2024, 2, 10),
        direction="sold",
        amount=Decimal("150.00"),
        quantity=Decimal("3"),
        item_name="Widget",
        normalized_name="widget",
        item_id=widget.id,
        line_no=0,
    )
    await add_transaction(
        session,
        user,
        doc2,
        txn_date=date(2024, 2, 15),
        direction="debit",
        amount=Decimal("25.00"),
        item_name="Shop Fees",
        normalized_name="shop fees",
        line_no=1,
    )
    await add_transaction(
        session,
        user,
        doc2,
        txn_date=None,
        direction="sold",
        amount=Decimal("60.00"),
        item_name="Widget",
        normalized_name="widget",
        item_id=widget.id,
        line_no=2,
    )
    # Excluded by default: duplicate, merged row and soft-deleted document.
    await add_transaction(
        session,
        user,
        doc2,
        txn_date=date(2024, 1, 6),
        direction="sold",
        amount=Decimal("999.00"),
        item_name="Widget",
        normalized_name="widget",
        item_id=widget.id,
        line_no=3,
        dup_status=DupStatus.POSSIBLE_DUPLICATE,
    )
    await add_transaction(
        session,
        user,
        doc2,
        txn_date=date(2024, 1, 7),
        direction="sold",
        amount=Decimal("500.00"),
        item_name="Widget",
        normalized_name="widget",
        item_id=widget.id,
        line_no=4,
        status=TxnStatus.MERGED,
        merged_into_id=first.id,
    )
    await add_transaction(
        session,
        user,
        deleted_doc,
        txn_date=date(2024, 2, 20),
        direction="sold",
        amount=Decimal("700.00"),
        item_name="Widget",
        normalized_name="widget",
        item_id=widget.id,
    )
    await add_transaction(
        session,
        user,
        doc2,
        txn_date=date(2024, 1, 8),
        direction="sold",
        amount=Decimal("333.00"),
        item_name="Widget",
        normalized_name="widget",
        item_id=widget.id,
        line_no=5,
        deleted=True,
    )
    await session.commit()
    return {"user": user, "widget": widget, "material": material, "doc1": doc1}


def _period_row(rows: list[dict], period: str) -> dict:
    return next(row for row in rows if row["period_start"] == period)


async def test_monthly_report_excludes_duplicates_merged_and_deleted(
    client: TestClient, session: AsyncSession, test_settings: Settings
) -> None:
    await seed_reports(session, test_settings)

    response = client.get("/api/v1/reports/monthly", params={"year": 2024})
    assert response.status_code == 200, response.text
    report = response.json()["data"]
    assert report["granularity"] == "month"
    assert len(report["rows"]) == 2

    january = _period_row(report["rows"], "2024-01-01")
    assert Decimal(january["debit_total"]) == Decimal("40.00")
    assert Decimal(january["credit_total"]) == Decimal("100.00")
    assert Decimal(january["amount_total"]) == Decimal("140.00")
    assert Decimal(january["net_total"]) == Decimal("60.00")
    assert Decimal(january["quantity_total"]) == Decimal("7")
    assert january["count"] == 2
    assert january["currency"] == "NPR"
    assert january["period_start_bs"].startswith("2080")

    february = _period_row(report["rows"], "2024-02-01")
    assert Decimal(february["debit_total"]) == Decimal("25.00")
    assert Decimal(february["credit_total"]) == Decimal("150.00")
    assert Decimal(february["net_total"]) == Decimal("125.00")

    assert len(report["totals"]) == 1
    grand_total = report["totals"][0]
    assert grand_total["currency"] == "NPR"
    assert Decimal(grand_total["amount_total"]) == Decimal("315.00")
    assert Decimal(grand_total["debit_total"]) == Decimal("65.00")
    assert Decimal(grand_total["credit_total"]) == Decimal("250.00")
    assert Decimal(grand_total["net_total"]) == Decimal("185.00")

    # Missing transaction dates use their document upload date for reports.
    assert report["undated"] == []

    # Money leaves the API as a decimal string, not a float.
    assert isinstance(january["debit_total"], str)


async def test_monthly_report_include_flags(
    client: TestClient, session: AsyncSession, test_settings: Settings
) -> None:
    await seed_reports(session, test_settings)

    duplicates = client.get(
        "/api/v1/reports/monthly",
        params={"year": 2024, "include_duplicates": True},
    ).json()["data"]
    january = _period_row(duplicates["rows"], "2024-01-01")
    assert Decimal(january["credit_total"]) == Decimal("1099.00")
    assert january["count"] == 3

    merged = client.get(
        "/api/v1/reports/monthly",
        params={"year": 2024, "include_merged": True},
    ).json()["data"]
    january = _period_row(merged["rows"], "2024-01-01")
    assert Decimal(january["credit_total"]) == Decimal("600.00")
    assert january["count"] == 3

    both = client.get(
        "/api/v1/reports/monthly",
        params={
            "year": 2024,
            "include_duplicates": True,
            "include_merged": True,
        },
    ).json()["data"]
    january = _period_row(both["rows"], "2024-01-01")
    assert Decimal(january["credit_total"]) == Decimal("1599.00")
    assert january["count"] == 4
    assert all(Decimal(row["credit_total"]) != Decimal("1932.00") for row in both["rows"])


async def test_yearly_report_and_date_filters(
    client: TestClient, session: AsyncSession, test_settings: Settings
) -> None:
    await seed_reports(session, test_settings)

    yearly = client.get("/api/v1/reports/yearly").json()["data"]
    assert len(yearly["rows"]) == 2
    row = yearly["rows"][0]
    assert row["period_start"] == "2024-01-01"
    assert Decimal(row["debit_total"]) == Decimal("65.00")
    assert Decimal(row["credit_total"]) == Decimal("250.00")
    assert Decimal(row["net_total"]) == Decimal("185.00")
    assert row["count"] == 4
    uploaded_date_row = _period_row(yearly["rows"], "2025-01-01")
    assert uploaded_date_row["count"] == 1
    assert Decimal(uploaded_date_row["credit_total"]) == Decimal("60.00")

    filtered = client.get(
        "/api/v1/reports/monthly",
        params={"date_from": "2024-02-01", "date_to": "2024-02-29"},
    ).json()["data"]
    assert [row["period_start"] for row in filtered["rows"]] == ["2024-02-01"]

    invalid = client.get(
        "/api/v1/reports/monthly",
        params={"date_from": "2024-03-01", "date_to": "2024-02-01"},
    )
    assert invalid.status_code == 422
    assert invalid.json()["error"]["code"] == "validation_error"


async def test_period_reports_fall_back_to_document_upload_date(
    client: TestClient, session: AsyncSession, test_settings: Settings
) -> None:
    user = await _user(session, test_settings)
    document = await create_document(session, user, filename="undated.csv")
    document.uploaded_at = datetime(2023, 7, 18, tzinfo=UTC)
    await add_transaction(
        session,
        user,
        document,
        txn_date=None,
        direction="bought",
        amount=Decimal("75.00"),
    )
    await session.commit()

    monthly = client.get("/api/v1/reports/monthly", params={"year": 2023}).json()["data"]
    assert len(monthly["rows"]) == 1
    assert monthly["rows"][0]["period_start"] == "2023-07-01"
    assert Decimal(monthly["rows"][0]["debit_total"]) == Decimal("75.00")
    assert monthly["undated"] == []

    yearly = client.get("/api/v1/reports/yearly").json()["data"]
    assert len(yearly["rows"]) == 1
    assert yearly["rows"][0]["period_start"] == "2023-01-01"
    assert Decimal(yearly["rows"][0]["debit_total"]) == Decimal("75.00")


async def test_item_report_groups_by_canonical_item(
    client: TestClient, session: AsyncSession, test_settings: Settings
) -> None:
    seeded = await seed_reports(session, test_settings)
    widget = seeded["widget"]

    report = client.get("/api/v1/reports/items").json()["data"]
    rows = {row["name"]: row for row in report["rows"]}
    assert set(rows) == {"Widget", "Material", "Shop Fees"}
    assert [row["name"] for row in report["rows"]] == ["Material", "Shop Fees", "Widget"]

    widget_row = rows["Widget"]
    assert widget_row["item_id"] == str(widget.id)
    assert Decimal(widget_row["credit_total"]) == Decimal("250.00")
    assert Decimal(widget_row["quantity_total"]) == Decimal("6")
    assert widget_row["count"] == 3

    material = rows["Material"]
    assert Decimal(material["debit_total"]) == Decimal("40.00")
    assert Decimal(material["net_total"]) == Decimal("-40.00")

    unlinked = rows["Shop Fees"]
    assert unlinked["item_id"] is None
    assert Decimal(unlinked["debit_total"]) == Decimal("25.00")

    assert report["undated"] == []


async def test_item_report_ranking_limit_period_and_display_currency(
    client: TestClient,
    session: AsyncSession,
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seeded = await seed_reports(session, test_settings)
    user = seeded["user"]
    widget = seeded["widget"]
    document = seeded["doc1"]
    await add_transaction(
        session,
        user,
        document,
        txn_date=date(2024, 3, 5),
        direction="bought",
        amount=Decimal("2.00"),
        quantity=Decimal("1"),
        item_name="Widget",
        normalized_name="widget",
        item_id=widget.id,
        currency="USD",
        line_no=6,
    )
    await add_transaction(
        session,
        user,
        document,
        txn_date=date(2024, 3, 5),
        direction="sold",
        amount=Decimal("15.00"),
        item_name="Gift Card",
        normalized_name="gift card",
        currency="NPR",
        line_no=7,
    )
    await session.commit()

    async def fake_historical_rates(
        base: str, quote: str, _start_date: date, _end_date: date
    ) -> dict[date, Decimal]:
        assert base == "USD"
        assert quote == "NPR"
        return {date(2024, 3, 5): Decimal("100")}

    monkeypatch.setattr("app.services.reports.historical_rates", fake_historical_rates)

    most_spent = client.get(
        "/api/v1/reports/items",
        params={
            "year": 2024,
            "display_currency": "npr",
            "limit": 2,
            "ranking": "most_spent",
        },
    )
    assert most_spent.status_code == 200, most_spent.text
    report = most_spent.json()["data"]
    assert report["display_currency"] == "NPR"
    assert report["exchange_rate_provider"] == "Frankfurter"
    assert [row["name"] for row in report["rows"]] == ["Widget", "Material"]
    widget_row = report["rows"][0]
    assert widget_row["count"] == 3
    assert Decimal(widget_row["debit_total"]) == Decimal("200.00")
    assert widget_row["source_currencies"] == ["NPR", "USD"]

    least_spent = client.get(
        "/api/v1/reports/items",
        params={
            "year": 2024,
            "month": 3,
            "display_currency": "NPR",
            "limit": 5,
            "ranking": "least_spent",
        },
    ).json()["data"]
    assert [row["name"] for row in least_spent["rows"]] == ["Widget"]

    invalid_month = client.get("/api/v1/reports/items", params={"month": 3})
    assert invalid_month.status_code == 422


async def test_ledger_running_balance_and_pagination(
    client: TestClient, session: AsyncSession, test_settings: Settings
) -> None:
    await seed_reports(session, test_settings)

    first_page = client.get("/api/v1/reports/ledger", params={"page": 1, "page_size": 2})
    assert first_page.status_code == 200, first_page.text
    payload = first_page.json()
    report = payload["data"]
    assert payload["meta"]["pagination"]["total"] == 4
    assert [Decimal(row["balance"]) for row in report["rows"]] == [
        Decimal("100.00"),
        Decimal("60.00"),
    ]
    assert report["rows"][0]["txn_date"] == "2024-01-05"
    assert report["rows"][0]["txn_date_bs"].startswith("2080")
    assert report["rows"][0]["debit_amount"] == "0"
    assert report["rows"][0]["credit_amount"] == "100.00"

    second_page = client.get("/api/v1/reports/ledger", params={"page": 2, "page_size": 2}).json()[
        "data"
    ]
    assert [Decimal(row["balance"]) for row in second_page["rows"]] == [
        Decimal("210.00"),
        Decimal("185.00"),
    ]

    totals = second_page["totals"][0]
    assert Decimal(totals["debit_total"]) == Decimal("65.00")
    assert Decimal(totals["credit_total"]) == Decimal("250.00")
    assert Decimal(totals["net_total"]) == Decimal("185.00")
    assert second_page["undated"][0]["count"] == 1


async def test_reports_filter_by_currency_and_direction(
    client: TestClient, session: AsyncSession, test_settings: Settings
) -> None:
    await seed_reports(session, test_settings)

    sold = client.get("/api/v1/reports/monthly", params={"year": 2024, "direction": "sold"}).json()[
        "data"
    ]
    january = _period_row(sold["rows"], "2024-01-01")
    assert Decimal(january["debit_total"]) == Decimal("0")
    assert Decimal(january["credit_total"]) == Decimal("100.00")

    usd = client.get("/api/v1/reports/monthly", params={"year": 2024, "currency": "USD"}).json()[
        "data"
    ]
    assert usd["rows"] == []
    assert usd["undated"] == []


async def test_upload_report_groups_files_and_does_not_double_count_duplicate_upload(
    client: TestClient, session: AsyncSession, test_settings: Settings
) -> None:
    user = await _user(session, test_settings)
    batch = UploadBatch(user_id=user.id, status="partial", file_count=2)
    session.add(batch)
    await session.flush()
    document = await create_document(session, user, filename="receipt.pdf")
    document.batch_id = batch.id
    await add_transaction(
        session,
        user,
        document,
        txn_date=date(2026, 12, 6),
        direction="bought",
        amount=Decimal("12.50"),
    )
    session.add_all(
        [
            UploadBatchItem(
                batch_id=batch.id,
                user_id=user.id,
                original_filename="receipt.pdf",
                document_id=document.id,
                sha256=document.sha256,
                size_bytes=10,
                status="done",
            ),
            UploadBatchItem(
                batch_id=batch.id,
                user_id=user.id,
                original_filename="receipt-copy.pdf",
                document_id=document.id,
                sha256=document.sha256,
                size_bytes=10,
                status="duplicate",
            ),
        ]
    )
    await session.commit()

    response = client.get("/api/v1/reports/uploads")
    assert response.status_code == 200, response.text
    report = response.json()["data"]
    assert report["document_count"] == 1
    assert report["transaction_count"] == 1
    assert len(report["batches"]) == 1
    batch_report = report["batches"][0]
    assert batch_report["transaction_count"] == 1
    assert len(batch_report["files"]) == 2
    duplicate_file = next(file for file in batch_report["files"] if file["status"] == "duplicate")
    assert duplicate_file["duplicate_of_document_id"] == str(document.id)
    assert batch_report["row_totals"][0]["count"] == 1
    document_items = batch_report["files"][0]["document"]["items"]
    assert len(document_items) == 1
    assert document_items[0]["item_name"] == "Widget"
    assert document_items[0]["quantity"] == "1"
    assert document_items[0]["unit_price"] == "12.50"
    assert document_items[0]["line_total"] == "12.50"
