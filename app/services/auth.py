"""Password verification and signed session-token helpers."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from pwdlib import PasswordHash

from app.core.config import Settings

password_hash = PasswordHash.recommended()
_dummy_password_hash = password_hash.hash("not-a-real-user-password")


def require_auth_secret(settings: Settings) -> str:
    secret = settings.auth_secret_key
    if secret is None:
        raise RuntimeError("AUTH_SECRET_KEY must be configured when authentication is enabled")
    value = secret.get_secret_value()
    if len(value.encode("utf-8")) < 32:
        raise RuntimeError("AUTH_SECRET_KEY must be at least 32 bytes")
    return value


def hash_password(password: str) -> str:
    return password_hash.hash(password)


def verify_password(password: str, stored_hash: str | None) -> bool:
    valid = password_hash.verify(password, stored_hash or _dummy_password_hash)
    return valid and stored_hash is not None


def create_session_token(user_id: uuid.UUID, settings: Settings) -> str:
    now = datetime.now(UTC)
    claims: dict[str, Any] = {
        "sub": str(user_id),
        "iat": now,
        "exp": now + timedelta(minutes=settings.auth_access_token_minutes),
        "iss": settings.app_name,
    }
    return jwt.encode(claims, require_auth_secret(settings), algorithm="HS256")


def decode_session_token(token: str, settings: Settings) -> uuid.UUID | None:
    try:
        claims = jwt.decode(
            token,
            require_auth_secret(settings),
            algorithms=["HS256"],
            issuer=settings.app_name,
        )
        subject = claims.get("sub")
        if not isinstance(subject, str):
            return None
        return uuid.UUID(subject)
    except (jwt.InvalidTokenError, ValueError):
        return None


__all__ = [
    "create_session_token",
    "decode_session_token",
    "hash_password",
    "require_auth_secret",
    "verify_password",
]
