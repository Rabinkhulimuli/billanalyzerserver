"""Shared test fixtures.

Tests run against a dedicated PostgreSQL database created from the SQLAlchemy
models. The production schema is still owned by Alembic (verified separately by
``alembic upgrade head`` / ``alembic check``).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path

import asyncpg
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.deps import ensure_public_user
from app.core.config import Settings, get_settings
from app.main import create_app
from app.models import Base

TEST_DATABASE = "appanalytics_test"


def _urls() -> tuple[str, str, str]:
    url = make_url(get_settings().database_url)
    test_sync = url.set(drivername="postgresql")
    admin_dsn = test_sync.set(database="postgres").render_as_string(hide_password=False)
    test_dsn = test_sync.set(database=TEST_DATABASE).render_as_string(hide_password=False)
    async_dsn = url.set(database=TEST_DATABASE).render_as_string(hide_password=False)
    return admin_dsn, test_dsn, async_dsn


async def _recreate_database() -> None:
    admin_dsn, _, async_dsn = _urls()
    admin = await asyncpg.connect(admin_dsn)
    try:
        await admin.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = $1 AND pid <> pg_backend_pid()",
            TEST_DATABASE,
        )
        await admin.execute(f'DROP DATABASE IF EXISTS "{TEST_DATABASE}"')
        await admin.execute(f'CREATE DATABASE "{TEST_DATABASE}"')
    finally:
        await admin.close()

    engine = create_async_engine(async_dsn, pool_pre_ping=True)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
    finally:
        await engine.dispose()


async def _drop_database() -> None:
    admin_dsn, _, _ = _urls()
    admin = await asyncpg.connect(admin_dsn)
    try:
        await admin.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = $1 AND pid <> pg_backend_pid()",
            TEST_DATABASE,
        )
        await admin.execute(f'DROP DATABASE IF EXISTS "{TEST_DATABASE}"')
    finally:
        await admin.close()


async def _truncate_tables() -> None:
    _, test_dsn, _ = _urls()
    connection = await asyncpg.connect(test_dsn)
    try:
        rows = await connection.fetch("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        if not rows:
            return
        names = ", ".join(f'"{row["tablename"]}"' for row in rows)
        await connection.execute(f"TRUNCATE {names} RESTART IDENTITY CASCADE")
    finally:
        await connection.close()


async def _fetch_value(query: str, *args: object) -> object:
    _, test_dsn, _ = _urls()
    connection = await asyncpg.connect(test_dsn)
    try:
        return await connection.fetchval(query, *args)
    finally:
        await connection.close()


@pytest.fixture(scope="session")
def database() -> Iterator[None]:
    asyncio.run(_recreate_database())
    yield
    asyncio.run(_drop_database())


@pytest.fixture(scope="session")
def test_settings(database: None, tmp_path_factory: pytest.TempPathFactory) -> Settings:
    _, _, async_dsn = _urls()
    storage = tmp_path_factory.mktemp("storage")
    return Settings(
        database_url=async_dsn,
        storage_dir=Path(storage),
        environment="test",
        log_json=False,
        worker_enabled=False,
        storage_backend="local",
        auto_merge_exact=False,
        auth_enabled=False,
    )


@pytest.fixture()
def client(test_settings: Settings) -> Iterator[TestClient]:
    # Each test starts from an empty database; the public user is re-seeded by
    # the application lifespan on startup.
    asyncio.run(_truncate_tables())
    with TestClient(create_app(test_settings)) as test_client:
        yield test_client


@pytest.fixture()
def fetch_value() -> Callable[..., object]:
    """Run a single scalar query against the test database."""

    def _fetch(query: str, *args: object) -> object:
        return asyncio.run(_fetch_value(query, *args))

    return _fetch


@pytest.fixture()
async def session(test_settings: Settings) -> AsyncIterator[AsyncSession]:
    """Async session for service-level tests (truncates the database first)."""
    await _truncate_tables()
    engine = create_async_engine(test_settings.database_url, pool_pre_ping=True)
    factory = async_sessionmaker(
        engine, class_=AsyncSession, expire_on_commit=False, autoflush=False
    )
    try:
        async with factory() as db_session:
            await ensure_public_user(db_session, test_settings)
            yield db_session
    finally:
        await engine.dispose()
