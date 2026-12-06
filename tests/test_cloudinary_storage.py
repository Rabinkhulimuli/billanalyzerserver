"""Cloudinary source storage behavior."""

from __future__ import annotations

import hashlib
import uuid
from pathlib import Path

import pytest

from app.core.config import Settings
from app.core.exceptions import CloudinaryStorageError
from app.services import cloudinary_storage

TEST_DATABASE_URL = "postgresql+asyncpg://test:test@localhost:5432/test"


def cloud_settings() -> Settings:
    return Settings(
        _env_file=None,
        database_url=TEST_DATABASE_URL,
        storage_backend="cloudinary",
        cloudinary_url="cloudinary://api-key:api-secret@example-cloud",
    )


def test_cloudinary_backend_requires_account_credentials(tmp_path: Path) -> None:
    with pytest.raises(CloudinaryStorageError, match="CLOUDINARY_URL is not configured"):
        cloudinary_storage.upload_asset(
            tmp_path / "receipt.png",
            settings=Settings(
                _env_file=None,
                database_url=TEST_DATABASE_URL,
                storage_backend="cloudinary",
            ),
            user_id=uuid.uuid4(),
            mime_type="image/png",
        )


def test_upload_uses_authenticated_assets_and_raw_extension(
    monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "receipt.csv"
    source.write_text("receipt", encoding="utf-8")
    upload_options: dict = {}
    monkeypatch.setattr(cloudinary_storage.cloudinary, "config", lambda **_kwargs: None)

    def fake_upload(path: str, **options: object) -> dict[str, str]:
        upload_options.update(options)
        assert Path(path).is_file()
        return {
            "public_id": str(options["public_id"]),
            "resource_type": str(options["resource_type"]),
            "format": "csv",
        }

    monkeypatch.setattr(cloudinary_storage.uploader, "upload", fake_upload)
    user_id = uuid.uuid4()

    public_id, resource_type, file_format = cloudinary_storage.upload_asset(
        source,
        settings=cloud_settings(),
        user_id=user_id,
        mime_type="text/csv",
    )

    assert public_id.startswith(f"appanalytics/{user_id}/")
    assert public_id.endswith(".csv")
    assert resource_type == "raw"
    assert file_format == "csv"
    assert upload_options["type"] == "authenticated"
    assert upload_options["overwrite"] is False


def test_download_uses_signed_url_and_verifies_content(
    monkeypatch, tmp_path: Path
) -> None:
    payload = b"receipt data"
    source = tmp_path / "source.png"
    source.write_bytes(payload)
    url_options: dict = {}
    monkeypatch.setattr(cloudinary_storage.cloudinary, "config", lambda **_kwargs: None)

    def fake_private_download_url(
        _public_id: str, _file_format: str | None, **options: object
    ) -> str:
        url_options.update(options)
        return source.as_uri()

    monkeypatch.setattr(
        cloudinary_storage.utils,
        "private_download_url",
        fake_private_download_url,
    )

    downloaded = cloudinary_storage.download_asset(
        settings=cloud_settings(),
        public_id="appanalytics/user/receipt",
        resource_type="image",
        file_format="png",
        mime_type="image/png",
        expected_size=len(payload),
        expected_sha256=hashlib.sha256(payload).hexdigest(),
    )
    try:
        assert downloaded.read_bytes() == payload
        assert downloaded.suffix == ".png"
        assert url_options["type"] == "authenticated"
        assert url_options["resource_type"] == "image"
        assert url_options["expires_at"] > 0
    finally:
        downloaded.unlink(missing_ok=True)
