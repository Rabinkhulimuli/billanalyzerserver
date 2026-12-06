"""Phase 2: batch upload, validation, dedupe, documents and jobs."""

from __future__ import annotations

import io
import uuid
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from app.core.config import Settings


def csv_bytes(token: str | None = None) -> bytes:
    marker = token or uuid.uuid4().hex
    return f"item,qty,amount\nWidget {marker},1,100\n".encode()


def png_bytes() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (4, 4), "white").save(buffer, format="PNG")
    return buffer.getvalue()


def upload(
    client: TestClient,
    files: list[tuple[str, bytes, str]],
    **form: str,
) -> dict:
    response = client.post(
        "/api/v1/uploads",
        files=[("files", (name, data, mime)) for name, data, mime in files],
        data=form,
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]


def test_upload_csv_creates_document_batch_and_job(client: TestClient, fetch_value) -> None:
    result = upload(client, [("receipt.csv", csv_bytes(), "text/csv")])

    assert result["status"] == "done"
    assert result["file_count"] == 1
    item = result["items"][0]
    assert item["status"] == "done"
    assert item["document_id"]
    assert item["sha256"]
    assert item["duplicate_of_document_id"] is None

    document = client.get(f"/api/v1/documents/{item['document_id']}").json()["data"]
    assert document["status"] == "uploaded"
    assert document["batch_id"] == result["batch_id"]
    assert document["mime_type"] == "text/csv"

    assert int(fetch_value("SELECT count(*) FROM jobs")) == 1
    assert int(fetch_value("SELECT count(*) FROM documents")) == 1


def test_duplicate_content_returns_existing_document(client: TestClient, fetch_value) -> None:
    payload = csv_bytes()
    first = upload(client, [("first.csv", payload, "text/csv")])
    second = upload(client, [("second.csv", payload, "text/csv")])

    first_id = first["items"][0]["document_id"]
    duplicate = second["items"][0]
    assert duplicate["status"] == "duplicate"
    assert duplicate["document_id"] == first_id
    assert duplicate["duplicate_of_document_id"] == first_id

    assert int(fetch_value("SELECT count(*) FROM documents")) == 1
    assert int(fetch_value("SELECT count(*) FROM jobs")) == 1


def test_mixed_batch_is_partial_and_keeps_good_files(client: TestClient, fetch_value) -> None:
    result = upload(
        client,
        [
            ("good.csv", csv_bytes(), "text/csv"),
            ("malware.exe", b"MZ not really an executable", "application/octet-stream"),
        ],
    )

    assert result["status"] == "partial"
    statuses = sorted(item["status"] for item in result["items"])
    assert statuses == ["done", "failed"]
    failed = next(item for item in result["items"] if item["status"] == "failed")
    assert "not allowed" in failed["error"].lower()

    assert int(fetch_value("SELECT count(*) FROM documents")) == 1
    documents = client.get("/api/v1/documents").json()["data"]
    assert len(documents) == 1


def test_all_invalid_files_mark_batch_failed(client: TestClient) -> None:
    result = upload(client, [("notes.exe", b"MZ", "application/octet-stream")])
    assert result["status"] == "failed"
    assert result["items"][0]["status"] == "failed"
    assert result["items"][0]["document_id"] is None
    assert client.get("/api/v1/documents").json()["meta"]["pagination"]["total"] == 0


def test_content_extension_mismatch_is_rejected(client: TestClient) -> None:
    result = upload(client, [("fake.pdf", png_bytes(), "application/pdf")])
    assert result["status"] == "failed"
    item = result["items"][0]
    assert item["status"] == "failed"
    assert "match" in item["error"].lower()


def test_batch_larger_than_limit_is_rejected(client: TestClient) -> None:
    files = [(f"file-{index}.csv", csv_bytes(), "text/csv") for index in range(21)]
    response = client.post(
        "/api/v1/uploads",
        files=[("files", (name, data, mime)) for name, data, mime in files],
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "too_many_files"
    assert client.get("/api/v1/uploads/batches").json()["meta"]["pagination"]["total"] == 0


def test_stored_files_use_random_safe_names(client: TestClient, test_settings: Settings) -> None:
    token = uuid.uuid4().hex
    upload(client, [(f"original-{token}.csv", csv_bytes(token), "text/csv")])

    stored = [path for path in Path(test_settings.storage_path).rglob("*") if path.is_file()]
    assert stored, "uploaded file should exist on disk"
    for path in stored:
        assert len(path.stem) == 32
        assert all(char in "0123456789abcdef" for char in path.stem)
        assert path.suffix == ".csv"
        assert token not in path.name


def test_soft_delete_is_visible_and_allows_reupload(client: TestClient, fetch_value) -> None:
    payload = csv_bytes()
    first = upload(client, [("receipt.csv", payload, "text/csv")])
    first_id = first["items"][0]["document_id"]

    deleted = client.delete(f"/api/v1/documents/{first_id}")
    assert deleted.status_code == 200
    assert deleted.json()["data"]["deleted_at"] is not None

    listed = client.get("/api/v1/documents").json()
    assert listed["meta"]["pagination"]["total"] == 0
    assert (
        client.get("/api/v1/documents", params={"include_deleted": True}).json()["meta"][
            "pagination"
        ]["total"]
        == 1
    )

    second = upload(client, [("receipt-again.csv", payload, "text/csv")])
    assert second["items"][0]["status"] == "done"
    assert second["items"][0]["document_id"] != first_id
    assert int(fetch_value("SELECT count(*) FROM documents")) == 2


def test_batch_hints_round_trip_and_batch_detail(client: TestClient) -> None:
    result = upload(
        client,
        [("ledger.csv", csv_bytes(), "text/csv")],
        hint_direction="sold",
        hint_currency="npr",
        hint_date="2081-04-15",
        hint_date_system="bs",
    )

    batch = client.get(f"/api/v1/uploads/batches/{result['batch_id']}").json()["data"]
    assert batch["status"] == "done"
    assert batch["hint_direction"] == "sold"
    assert batch["hint_currency"] == "NPR"
    assert batch["hint_date"] == "2081-04-15"
    assert batch["hint_date_system"] == "bs"
    assert len(batch["items"]) == 1

    listing = client.get("/api/v1/uploads/batches").json()
    assert listing["meta"]["pagination"]["total"] == 1
    assert listing["data"][0]["id"] == result["batch_id"]


def test_missing_documents_return_not_found(client: TestClient) -> None:
    response = client.get(f"/api/v1/documents/{uuid.uuid4()}")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
