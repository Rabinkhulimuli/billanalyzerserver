"""Public workspace settings schemas."""

from __future__ import annotations

import uuid

from pydantic import AliasChoices, BaseModel, ConfigDict, Field


class SettingsOut(BaseModel):
    user_id: uuid.UUID = Field(validation_alias=AliasChoices("user_id", "id"))
    email: str
    auto_merge_exact: bool
    auth_enabled: bool = True

    model_config = ConfigDict(
        populate_by_name=True,
        json_schema_extra={
            "example": {
                "user_id": "00000000-0000-0000-0000-000000000001",
                "email": "user@example.com",
                "auto_merge_exact": False,
                "auth_enabled": True,
            }
        },
    )


class SettingsPatch(BaseModel):
    auto_merge_exact: bool | None = None
