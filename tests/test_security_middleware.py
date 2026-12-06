from __future__ import annotations

from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app


def _client(
    *,
    rate_limit_requests: int = 120,
    auth_rate_limit_requests: int = 5,
    environment: str = "test",
) -> TestClient:
    settings = Settings(
        database_url="postgresql+psycopg://user:pass@localhost/app",
        environment=environment,
        rate_limit_requests=rate_limit_requests,
        auth_rate_limit_requests=auth_rate_limit_requests,
        log_json=False,
    )
    return TestClient(create_app(settings))


def test_api_rate_limit_returns_standard_429_response() -> None:
    client = _client(rate_limit_requests=2)
    try:
        assert client.get("/api/v1/missing").status_code == 404
        assert client.get("/api/v1/missing").status_code == 404

        limited = client.get("/api/v1/missing")
    finally:
        client.close()

    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "rate_limit_exceeded"
    assert int(limited.headers["Retry-After"]) > 0
    assert limited.headers["X-RateLimit-Remaining"] == "0"
    assert limited.headers["X-Request-ID"]


def test_authentication_routes_use_the_stricter_limit() -> None:
    client = _client(rate_limit_requests=100, auth_rate_limit_requests=2)
    try:
        assert client.post("/api/v1/auth/login", json={}).status_code == 422
        assert client.post("/api/v1/auth/login", json={}).status_code == 422
        limited = client.post("/api/v1/auth/login", json={})
    finally:
        client.close()

    assert limited.status_code == 429
    assert limited.headers["X-RateLimit-Limit"] == "2"


def test_security_headers_and_production_hsts() -> None:
    client = _client(environment="production")
    try:
        response = client.get("/openapi.json")
        docs = client.get("/docs")
    finally:
        client.close()

    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Content-Security-Policy"].startswith("default-src 'none'")
    assert response.headers["Strict-Transport-Security"].startswith("max-age=31536000")
    assert "Content-Security-Policy" not in docs.headers
