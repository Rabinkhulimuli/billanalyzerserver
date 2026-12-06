"""Application settings loaded from environment / .env."""

from __future__ import annotations

import uuid
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url

DEFAULT_STORAGE_DIR = Path("storage")


class Settings(BaseSettings):
    """Runtime configuration loaded from environment variables or ``.env``."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "AppAnalytics"
    environment: str = "development"
    debug: bool = False
    log_level: str = "INFO"
    log_json: bool = True

    database_url: str = Field(default="", validate_default=True)

    storage_backend: Literal["local", "cloudinary"] = "cloudinary"
    storage_dir: Path = DEFAULT_STORAGE_DIR
    cloudinary_url: SecretStr | None = None
    cloudinary_folder: str = "appanalytics"
    max_upload_mb: int = 25
    max_batch_files: int = 20
    allowed_extensions: list[str] = [
        ".csv",
        ".xls",
        ".xlsx",
        ".pdf",
        ".png",
        ".jpg",
        ".jpeg",
        ".tif",
        ".tiff",
        ".webp",
        ".bmp",
    ]

    public_user_id: uuid.UUID = uuid.UUID("00000000-0000-0000-0000-000000000001")
    public_user_email: str = "public@local"
    auth_enabled: bool = True
    auth_secret_key: SecretStr | None = None
    auth_access_token_minutes: int = Field(default=60, ge=5, le=1440)
    auth_cookie_name: str = "appanalytics_session"
    auth_cookie_secure: bool = False

    phash_max_distance: int = Field(default=10, ge=0, le=64)
    fuzzy_name_threshold: int = Field(default=90, ge=0, le=100)
    item_cluster_threshold: int = Field(default=88, ge=0, le=100)
    fuzzy_amount_tolerance: Decimal = Decimal("0.01")
    auto_merge_exact: bool = False

    enable_bs_dates: bool = True
    default_date_system: str = "auto"
    day_first_dates: bool = True

    ocr_lang: str = "eng+nep"
    tesseract_cmd: str | None = None
    poppler_path: str | None = None
    max_ocr_pages: int = 20
    ai_extraction_enabled: bool = False
    openai_api_key: SecretStr | None = None
    openai_model: str = "gpt-4.1-mini"

    worker_enabled: bool = True
    worker_concurrency: int = Field(default=1, ge=1, le=8)
    worker_poll_interval: float = Field(default=1.0, gt=0)
    job_max_attempts: int = Field(default=3, ge=1, le=10)
    job_backoff_base_seconds: float = Field(default=2.0, ge=0)

    low_confidence_threshold: float = Field(default=0.6, ge=0, le=1)
    cors_origins: list[str] = []
    rate_limit_requests: int = Field(default=120, ge=1, le=100_000)
    rate_limit_window_seconds: int = Field(default=60, ge=1, le=3_600)
    auth_rate_limit_requests: int = Field(default=5, ge=1, le=1_000)
    auth_rate_limit_window_seconds: int = Field(default=60, ge=1, le=3_600)

    @field_validator("allowed_extensions")
    @classmethod
    def _normalise_extensions(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for item in value:
            ext = item.strip().lower()
            if not ext:
                continue
            if not ext.startswith("."):
                ext = f".{ext}"
            cleaned.append(ext)
        return sorted(set(cleaned))

    @field_validator("tesseract_cmd", "poppler_path", mode="before")
    @classmethod
    def _blank_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("database_url")
    @classmethod
    def _require_database_url(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("DATABASE_URL must be configured")
        url = make_url(value.strip())
        if url.drivername not in {
            "postgres",
            "postgresql",
            "postgresql+asyncpg",
            "postgresql+psycopg",
            "postgresql+psycopg2",
        }:
            raise ValueError("DATABASE_URL must use a PostgreSQL driver")
        if url.drivername != "postgresql+psycopg":
            url = url.set(drivername="postgresql+psycopg")
        return url.render_as_string(hide_password=False)

    @field_validator("default_date_system")
    @classmethod
    def _validate_date_system(cls, value: str) -> str:
        lowered = value.strip().lower()
        if lowered not in {"auto", "ad", "bs"}:
            raise ValueError("default_date_system must be one of: auto, ad, bs")
        return lowered

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @property
    def storage_path(self) -> Path:
        return Path(self.storage_dir).expanduser()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings instance."""
    return Settings()
