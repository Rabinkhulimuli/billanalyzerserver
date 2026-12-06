"""Domain exceptions and their HTTP mapping."""

from __future__ import annotations

from typing import Any


class AppError(Exception):
    """Base class for expected, user-facing errors."""

    status_code = 400
    code = "bad_request"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        status_code: int | None = None,
        details: Any = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        if status_code is not None:
            self.status_code = status_code
        self.details = details


class NotFoundError(AppError):
    status_code = 404
    code = "not_found"


class AuthenticationError(AppError):
    status_code = 401
    code = "authentication_failed"


class ConflictError(AppError):
    status_code = 409
    code = "conflict"


class UnsupportedFileError(AppError):
    status_code = 415
    code = "unsupported_file"


class FileTooLargeError(AppError):
    status_code = 413
    code = "file_too_large"


class ExtractionError(AppError):
    status_code = 422
    code = "extraction_failed"


class ProcessingError(AppError):
    status_code = 500
    code = "processing_failed"


class CloudinaryStorageError(AppError):
    status_code = 502
    code = "cloudinary_storage_failed"
