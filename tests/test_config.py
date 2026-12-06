from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.config import Settings


def _settings_without_dotenv() -> Settings:
    return Settings(_env_file=None)  # pyright: ignore[reportCallIssue]


def test_database_url_is_required_without_environment_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)

    with pytest.raises(ValidationError, match="database_url"):
        _settings_without_dotenv()


def test_database_url_is_loaded_from_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_url = "postgresql+psycopg://user:pass@db.example:5432/app"
    monkeypatch.setenv("DATABASE_URL", database_url)

    assert _settings_without_dotenv().database_url == database_url


@pytest.mark.parametrize(
    "database_url",
    [
        "postgres://user:pass@db.example:5432/app",
        "postgresql://user:pass@db.example:5432/app",
        "postgresql+asyncpg://user:pass@db.example:5432/app",
        "postgresql+psycopg://user:pass@db.example:5432/app",
        "postgresql+psycopg2://user:pass@db.example:5432/app",
    ],
)
def test_postgres_urls_are_normalized_to_psycopg(
    monkeypatch: pytest.MonkeyPatch,
    database_url: str,
) -> None:
    monkeypatch.setenv("DATABASE_URL", database_url)

    assert _settings_without_dotenv().database_url == (
        "postgresql+psycopg://user:pass@db.example:5432/app"
    )


def test_database_url_preserves_channel_binding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql://user:pass@db.example:5432/app?channel_binding=require",
    )

    assert _settings_without_dotenv().database_url == (
        "postgresql+psycopg://user:pass@db.example:5432/app?channel_binding=require"
    )
