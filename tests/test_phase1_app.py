"""Phase 1: app skeleton, public access, health and error envelopes."""

from __future__ import annotations

from fastapi.testclient import TestClient

PUBLIC_USER_ID = "00000000-0000-0000-0000-000000000001"


def test_health_reports_database_ready(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["data"]["status"] == "ok"
    assert body["data"]["database"] == "ok"
    assert body["data"]["auth_enabled"] is False
    assert body["meta"]["request_id"]


def test_request_id_is_generated_and_echoed(client: TestClient) -> None:
    generated = client.get("/health")
    assert generated.headers["X-Request-ID"]

    echoed = client.get("/health", headers={"X-Request-ID": "trace-123"})
    assert echoed.headers["X-Request-ID"] == "trace-123"
    assert echoed.json()["meta"]["request_id"] == "trace-123"


def test_settings_are_public_and_use_the_seeded_user(client: TestClient) -> None:
    response = client.get("/api/v1/settings")
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["user_id"] == PUBLIC_USER_ID
    assert data["email"] == "public@local"
    assert data["auth_enabled"] is False


def test_settings_patch_persists(client: TestClient) -> None:
    updated = client.patch("/api/v1/settings", json={"auto_merge_exact": True})
    assert updated.status_code == 200
    assert updated.json()["data"]["auto_merge_exact"] is True

    reread = client.get("/api/v1/settings")
    assert reread.json()["data"]["auto_merge_exact"] is True

    client.patch("/api/v1/settings", json={"auto_merge_exact": False})


def test_validation_errors_use_the_error_envelope(client: TestClient) -> None:
    response = client.patch("/api/v1/settings", json={"auto_merge_exact": "not-a-bool"})
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "validation_error"
    assert error["details"]


def test_unknown_routes_return_the_error_envelope(client: TestClient) -> None:
    response = client.get("/api/v1/does-not-exist")
    assert response.status_code == 404
    error = response.json()["error"]
    assert error["code"] == "not_found"


def test_openapi_schema_is_public(client: TestClient) -> None:
    response = client.get("/openapi.json")
    assert response.status_code == 200
    schema = response.json()
    assert schema["info"]["title"] == "AppAnalytics"
    assert "/health" in schema["paths"]
    assert "/api/v1/settings" in schema["paths"]
