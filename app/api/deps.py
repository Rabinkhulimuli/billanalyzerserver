"""FastAPI dependencies for database sessions and authenticated users."""

from __future__ import annotations

from collections.abc import AsyncIterator

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.exceptions import AuthenticationError
from app.models import User
from app.services.auth import decode_session_token


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    database = request.app.state.db
    async with database.session_factory() as session:
        yield session


async def ensure_public_user(session: AsyncSession, settings: Settings) -> User:
    """Return the legacy user in explicitly unauthenticated development mode."""
    user = await session.get(User, settings.public_user_id)
    if user is not None:
        return user
    user = await session.scalar(
        select(User).where(User.email == settings.public_user_email.lower())
    )
    if user is not None:
        return user
    user = User(
        id=settings.public_user_id,
        email=settings.public_user_email.lower(),
        password_hash=None,
        auto_merge_exact=settings.auto_merge_exact,
    )
    session.add(user)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        user = await session.get(User, settings.public_user_id)
        if user is None:
            raise
    else:
        await session.refresh(user)
    return user


async def get_current_user(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> User:
    """Resolve the cookie-authenticated account, with a test-only legacy mode."""
    settings: Settings = request.app.state.settings
    if not settings.auth_enabled:
        return await ensure_public_user(session, settings)

    token = request.cookies.get(settings.auth_cookie_name)
    if not token:
        raise AuthenticationError("Sign in to continue")
    user_id = decode_session_token(token, settings)
    if user_id is None:
        raise AuthenticationError("Session is invalid or expired")
    user = await session.get(User, user_id)
    if user is None or user.password_hash is None:
        raise AuthenticationError("Session is invalid or expired")
    return user
