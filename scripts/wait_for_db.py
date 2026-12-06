"""Wait until PostgreSQL accepts connections (used by the Docker entrypoint)."""

from __future__ import annotations

import asyncio
import sys
import time

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings


async def wait_for_db(timeout_seconds: float = 60.0) -> None:
    engine = create_async_engine(
        get_settings().database_url,
        connect_args={"connect_timeout": 3},
        pool_pre_ping=True,
    )
    deadline = time.monotonic() + timeout_seconds
    last_error: Exception | None = None
    try:
        while time.monotonic() < deadline:
            try:
                async with engine.connect():
                    print("Database is ready", flush=True)
                    return
            except (OSError, SQLAlchemyError) as exc:
                last_error = exc
                print(f"Waiting for database: {exc.__class__.__name__}", flush=True)
                await asyncio.sleep(1.0)
        raise SystemExit(
            f"Database did not become ready in {timeout_seconds:.0f}s: {last_error}"
        )
    finally:
        await engine.dispose()


if __name__ == "__main__":
    try:
        asyncio.run(wait_for_db())
    except KeyboardInterrupt:  # pragma: no cover
        sys.exit(130)
