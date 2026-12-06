"""Health check endpoint."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app import __version__
from app.core.responses import error_payload, success

router = APIRouter(tags=["health"])


@router.get("/health", summary="Liveness and database readiness")
async def health(request: Request) -> JSONResponse:
    settings = request.app.state.settings
    database_ok = True
    database_error: str | None = None
    try:
        async with request.app.state.db.engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        database_ok = False
        database_error = exc.__class__.__name__

    payload = {
        "status": "ok" if database_ok else "degraded",
        "database": "ok" if database_ok else "unavailable",
        "database_error": database_error,
        "version": __version__,
        "environment": settings.environment,
        "auth_enabled": settings.auth_enabled,
        "timestamp": datetime.now(UTC).isoformat(),
    }
    if database_ok:
        return JSONResponse(status_code=200, content=success(payload))
    return JSONResponse(
        status_code=503,
        content=error_payload(
            "database_unavailable",
            "The database is not reachable",
            details=payload,
        ),
    )
