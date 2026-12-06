"""Application factory and ASGI entrypoint."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import __version__
from app.api.deps import ensure_public_user
from app.api.health import router as health_router
from app.api.v1.router import router as v1_router
from app.core.config import Settings, get_settings
from app.core.db import Database
from app.core.enums import JobType
from app.core.exceptions import AppError
from app.core.logging import configure_logging
from app.core.middleware import (
    RateLimitMiddleware,
    RequestContextMiddleware,
    SecurityHeadersMiddleware,
)
from app.core.responses import error_payload
from app.services.auth import require_auth_secret
from app.services.processing import process_document
from app.workers.runner import register_handler, start_workers, stop_workers

logger = logging.getLogger(__name__)

register_handler(JobType.PROCESS_DOCUMENT, process_document)
register_handler(JobType.REPROCESS_DOCUMENT, process_document)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = app.state.settings
    storage_root = settings.storage_path
    storage_root.mkdir(parents=True, exist_ok=True)
    app.state.storage_root = storage_root

    if settings.auth_enabled:
        require_auth_secret(settings)
    else:
        try:
            async with app.state.db.session_factory() as session:
                await ensure_public_user(session, settings)
        except SQLAlchemyError as exc:
            logger.warning("Could not bootstrap public user: %s", exc.__class__.__name__)
        else:
            logger.info("Legacy public workspace user ready", extra={"path": "/startup"})

    worker_tasks = []
    if settings.worker_enabled:
        worker_tasks = start_workers(
            app, settings.worker_concurrency, settings.worker_poll_interval
        )

    try:
        yield
    finally:
        await stop_workers(worker_tasks)
        await app.state.db.dispose()


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build a FastAPI app; tests pass their own settings."""
    resolved = settings or get_settings()
    configure_logging(resolved.log_level, json_output=resolved.log_json)

    app = FastAPI(
        title=resolved.app_name,
        version=__version__,
        description=(
            "Receipt, invoice and ledger extraction backend with account-scoped data."
        ),
        lifespan=lifespan,
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
    )
    app.state.settings = resolved
    app.state.db = Database(resolved.database_url)

    app.add_middleware(RateLimitMiddleware, settings=resolved)
    app.add_middleware(
        SecurityHeadersMiddleware,
        hsts_enabled=(
            resolved.auth_cookie_secure
            or resolved.environment.lower() in {"prod", "production"}
        ),
    )
    app.add_middleware(RequestContextMiddleware)
    if resolved.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=resolved.cors_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
            expose_headers=[
                "X-Request-ID",
                "Retry-After",
                "X-RateLimit-Limit",
                "X-RateLimit-Remaining",
                "X-RateLimit-Reset",
            ],
        )

    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=error_payload(exc.code, exc.message, details=exc.details),
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content=error_payload(
                "validation_error",
                "Request validation failed",
                details=exc.errors(),
            ),
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {
            404: "not_found",
            405: "method_not_allowed",
            413: "file_too_large",
            415: "unsupported_file",
        }.get(exc.status_code, "http_error")
        return JSONResponse(
            status_code=exc.status_code,
            content=error_payload(code, str(exc.detail)),
            headers=getattr(exc, "headers", None),
        )

    @app.exception_handler(SQLAlchemyError)
    async def handle_database_error(request: Request, exc: SQLAlchemyError) -> JSONResponse:
        logger.exception("Database error", extra={"path": request.url.path})
        return JSONResponse(
            status_code=500,
            content=error_payload("database_error", "A database error occurred"),
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled error", extra={"path": request.url.path})
        return JSONResponse(
            status_code=500,
            content=error_payload("internal_error", "An unexpected error occurred"),
        )

    app.include_router(health_router)
    app.include_router(v1_router, prefix="/api/v1")
    return app


app = create_app()
