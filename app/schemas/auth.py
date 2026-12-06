"""Authentication request and response schemas."""

from __future__ import annotations

import uuid

from pydantic import BaseModel, ConfigDict, EmailStr, Field, SecretStr


class CredentialsIn(BaseModel):
    email: EmailStr
    password: SecretStr = Field(min_length=12, max_length=128)


class AuthUserOut(BaseModel):
    id: uuid.UUID
    email: EmailStr
    auto_merge_exact: bool

    model_config = ConfigDict(from_attributes=True)


__all__ = ["AuthUserOut", "CredentialsIn"]
