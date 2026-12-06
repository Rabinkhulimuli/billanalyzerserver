"""Wait until PostgreSQL accepts connections (used by the Docker entrypoint)."""

from __future__ import annotations

import asyncio
import sys
import time

import asyncpg

from app.core.config import get_settings


def _dsn(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


async def wait_for_db(timeout_seconds: float = 60.0) -> None:
    dsn = _dsn(get_settings().database_url)
    deadline = time.monotonic() + timeout_seconds
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            connection = await asyncpg.connect(dsn, timeout=3)
            await connection.close()
            print("Database is ready", flush=True)
            return
        except (OSError, asyncpg.PostgresError) as exc:
            last_error = exc
            print(f"Waiting for database: {exc.__class__.__name__}", flush=True)
            await asyncio.sleep(1.0)
    raise SystemExit(f"Database did not become ready in {timeout_seconds:.0f}s: {last_error}")


if __name__ == "__main__":
    try:
        asyncio.run(wait_for_db())
    except KeyboardInterrupt:  # pragma: no cover
        sys.exit(130)
