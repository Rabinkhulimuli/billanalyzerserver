"""Request-id and timing middleware."""

from __future__ import annotations

import logging
import math
import time
import uuid
from collections import OrderedDict

from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

from app.core.config import Settings
from app.core.logging import request_id_var
from app.core.responses import error_payload

access_logger = logging.getLogger("app.access")


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Attach an X-Request-ID to every request and emit one access log line."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex
        token = request_id_var.set(request_id)
        started = time.perf_counter()
        try:
            response = await call_next(request)
            duration_ms = round((time.perf_counter() - started) * 1000, 2)
            response.headers["X-Request-ID"] = request_id
            access_logger.info(
                "request completed",
                extra={
                    "method": request.method,
                    "path": request.url.path,
                    "status_code": response.status_code,
                    "duration_ms": duration_ms,
                },
            )
            if duration_ms > 5000:
                access_logger.warning(
                    "slow request",
                    extra={
                        "method": request.method,
                        "path": request.url.path,
                        "status_code": response.status_code,
                        "duration_ms": duration_ms,
                    },
                )
            return response
        finally:
            request_id_var.reset(token)


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Apply fixed-window per-client limits to API requests."""

    _MAX_CLIENTS = 10_000
    _AUTH_PATHS = {"/api/v1/auth/login", "/api/v1/auth/register"}

    def __init__(self, app, *, settings: Settings) -> None:
        super().__init__(app)
        self.settings = settings
        self._windows: OrderedDict[tuple[str, str], tuple[int, int]] = OrderedDict()

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        path = request.url.path
        if request.method == "OPTIONS" or not path.startswith("/api/v1/"):
            return await call_next(request)

        auth_request = request.method == "POST" and path in self._AUTH_PATHS
        scope = "auth" if auth_request else "api"
        limit = (
            self.settings.auth_rate_limit_requests
            if auth_request
            else self.settings.rate_limit_requests
        )
        window_seconds = (
            self.settings.auth_rate_limit_window_seconds
            if auth_request
            else self.settings.rate_limit_window_seconds
        )
        now = time.monotonic()
        window_id = int(now // window_seconds)
        client_host = request.client.host if request.client is not None else "unknown"
        key = (client_host, scope)
        current_window, count = self._windows.get(key, (window_id, 0))
        if current_window != window_id:
            count = 0

        reset_after = max(1, math.ceil((window_id + 1) * window_seconds - now))
        if count >= limit:
            return JSONResponse(
                status_code=429,
                content=error_payload(
                    "rate_limit_exceeded",
                    "Too many requests. Please try again later.",
                ),
                headers={
                    "Retry-After": str(reset_after),
                    "X-RateLimit-Limit": str(limit),
                    "X-RateLimit-Remaining": "0",
                    "X-RateLimit-Reset": str(reset_after),
                },
            )

        self._windows[key] = (window_id, count + 1)
        self._windows.move_to_end(key)
        if len(self._windows) > self._MAX_CLIENTS:
            self._windows.popitem(last=False)

        response = await call_next(request)
        response.headers["X-RateLimit-Limit"] = str(limit)
        response.headers["X-RateLimit-Remaining"] = str(limit - count - 1)
        response.headers["X-RateLimit-Reset"] = str(reset_after)
        return response


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Add browser security headers equivalent to common Helmet defaults."""

    def __init__(self, app, *, hsts_enabled: bool) -> None:
        super().__init__(app)
        self.hsts_enabled = hsts_enabled

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-XSS-Protection", "0")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("X-DNS-Prefetch-Control", "off")
        response.headers.setdefault("X-Permitted-Cross-Domain-Policies", "none")
        response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        response.headers.setdefault("Cross-Origin-Resource-Policy", "same-site")
        response.headers.setdefault("Origin-Agent-Cluster", "?1")
        response.headers.setdefault(
            "Permissions-Policy",
            "camera=(), microphone=(), geolocation=()",
        )
        if request.url.path not in {"/docs", "/redoc", "/docs/oauth2-redirect"}:
            response.headers.setdefault(
                "Content-Security-Policy",
                "default-src 'none'; base-uri 'none'; form-action 'none'; "
                "frame-ancestors 'none'; object-src 'none'",
            )
        if self.hsts_enabled:
            response.headers.setdefault(
                "Strict-Transport-Security",
                "max-age=31536000; includeSubDomains",
            )
        if "X-Powered-By" in response.headers:
            del response.headers["X-Powered-By"]
        return response
