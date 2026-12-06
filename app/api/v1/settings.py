"""Public workspace settings endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_app_settings, get_current_user, get_session
from app.core.config import Settings
from app.core.responses import success
from app.models import User
from app.schemas.settings import SettingsOut, SettingsPatch

router = APIRouter(prefix="/settings", tags=["settings"])


@router.get("", summary="Get current account settings")
async def read_settings(
    user: User = Depends(get_current_user),
    settings: Settings = Depends(get_app_settings),
) -> dict:
    return success(
        SettingsOut(
            user_id=user.id,
            email=user.email,
            auto_merge_exact=user.auto_merge_exact,
            auth_enabled=settings.auth_enabled,
        )
    )


@router.patch("", summary="Update current account settings")
async def update_settings(
    payload: SettingsPatch,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    if payload.auto_merge_exact is not None:
        user.auto_merge_exact = payload.auto_merge_exact
        await session.commit()
        await session.refresh(user)
    return success(SettingsOut.model_validate(user, from_attributes=True))
