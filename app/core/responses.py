"""Consistent response envelopes and error payloads."""

from __future__ import annotations

from typing import Any

from app.core.logging import get_request_id


def success(data: Any, meta: dict[str, Any] | None = None) -> dict[str, Any]:
    """Wrap a successful payload in the standard envelope."""
    payload_meta: dict[str, Any] = dict(meta or {})
    request_id = get_request_id()
    if request_id:
        payload_meta["request_id"] = request_id
    return {"data": data, "meta": payload_meta}


def error_payload(
    code: str,
    message: str,
    *,
    details: Any = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    """Build the standard error envelope."""
    return {
        "error": {
            "code": code,
            "message": message,
            "details": details,
            "request_id": request_id or get_request_id(),
        }
    }
