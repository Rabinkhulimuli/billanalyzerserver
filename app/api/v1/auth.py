"""Account registration, login, and session endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Response
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_app_settings, get_current_user, get_session
from app.core.config import Settings
from app.core.exceptions import AppError, AuthenticationError, ConflictError
from app.core.responses import success
from app.models import User
from app.schemas.auth import AuthUserOut, CredentialsIn
from app.services.auth import create_session_token, hash_password, verify_password

router = APIRouter(prefix="/auth", tags=["authentication"])


def _require_enabled(settings: Settings) -> None:
    if not settings.auth_enabled:
        raise AppError(
            "Authentication is disabled",
            code="authentication_disabled",
            status_code=404,
        )


def _set_session_cookie(response: Response, user: User, settings: Settings) -> None:
    secure = settings.auth_cookie_secure or settings.environment.lower() in {"prod", "production"}
    response.set_cookie(
        key=settings.auth_cookie_name,
        value=create_session_token(user.id, settings),
        max_age=settings.auth_access_token_minutes * 60,
        httponly=True,
        secure=secure,
        samesite="lax",
        path="/",
    )
    response.headers["Cache-Control"] = "no-store"


@router.post("/register", summary="Create an account")
async def register(
    payload: CredentialsIn,
    response: Response,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> dict:
    _require_enabled(settings)
    email = str(payload.email).strip().lower()
    existing = await session.scalar(
        select(User.id).where(func.lower(User.email) == email)
    )
    if existing is not None:
        raise ConflictError("An account with this email already exists")

    user = User(
        email=email,
        password_hash=hash_password(payload.password.get_secret_value()),
        auto_merge_exact=settings.auto_merge_exact,
    )
    session.add(user)
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise ConflictError("An account with this email already exists") from exc
    await session.refresh(user)
    _set_session_cookie(response, user, settings)
    return success(AuthUserOut.model_validate(user))


@router.post("/login", summary="Sign in")
async def login(
    payload: CredentialsIn,
    response: Response,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> dict:
    _require_enabled(settings)
    email = str(payload.email).strip().lower()
    user = await session.scalar(
        select(User).where(func.lower(User.email) == email)
    )
    if user is None or not verify_password(
        payload.password.get_secret_value(),
        user.password_hash if user is not None else None,
    ):
        raise AuthenticationError("Invalid email or password")

    _set_session_cookie(response, user, settings)
    return success(AuthUserOut.model_validate(user))


@router.post("/logout", summary="Sign out")
async def logout(
    response: Response,
    settings: Settings = Depends(get_app_settings),
) -> dict:
    _require_enabled(settings)
    secure = settings.auth_cookie_secure or settings.environment.lower() in {"prod", "production"}
    response.delete_cookie(
        key=settings.auth_cookie_name,
        path="/",
        httponly=True,
        secure=secure,
        samesite="lax",
    )
    response.headers["Cache-Control"] = "no-store"
    return success({"logged_out": True})


@router.get("/me", summary="Get the signed-in account")
async def me(user: User = Depends(get_current_user)) -> dict:
    return success(AuthUserOut.model_validate(user))
