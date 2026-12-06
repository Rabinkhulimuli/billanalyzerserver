"""Authentication and per-account data isolation."""

from __future__ import annotations

from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.main import create_app


async def test_accounts_only_see_their_own_uploaded_documents(
    session: AsyncSession,
    test_settings: Settings,
) -> None:
    settings = test_settings.model_copy(
        update={
            "auth_enabled": True,
            "auth_secret_key": SecretStr("test-only-session-signing-key-with-32-bytes"),
        }
    )
    with TestClient(create_app(settings)) as alice:
        registration = alice.post(
            "/api/v1/auth/register",
            json={"email": "alice@example.com", "password": "correct horse battery staple"},
        )
        assert registration.status_code == 200, registration.text
        assert "httponly" in registration.headers["set-cookie"].lower()
        assert registration.json()["data"]["email"] == "alice@example.com"

        upload = alice.post(
            "/api/v1/uploads",
            files=[("files", ("alice.csv", b"item,amount\nCoffee,4.50\n", "text/csv"))],
        )
        assert upload.status_code == 200, upload.text
        documents = alice.get("/api/v1/documents")
        assert documents.status_code == 200, documents.text
        document_id = documents.json()["data"][0]["id"]

        with TestClient(create_app(settings)) as bob:
            registration = bob.post(
                "/api/v1/auth/register",
                json={"email": "bob@example.com", "password": "correct horse battery staple"},
            )
            assert registration.status_code == 200, registration.text
            assert bob.get("/api/v1/documents").json()["data"] == []
            assert bob.get(f"/api/v1/documents/{document_id}").status_code == 404

        alice.post("/api/v1/auth/logout")
        assert alice.get("/api/v1/documents").status_code == 401
        login = alice.post(
            "/api/v1/auth/login",
            json={"email": "alice@example.com", "password": "correct horse battery staple"},
        )
        assert login.status_code == 200, login.text
        assert alice.get("/api/v1/auth/me").json()["data"]["email"] == "alice@example.com"
        assert alice.get("/api/v1/documents").status_code == 200
