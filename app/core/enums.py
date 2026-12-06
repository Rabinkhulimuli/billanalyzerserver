"""Shared enums.

The database stores these values as VARCHAR + CHECK constraints (see models);
these StrEnums are the single Python-side source of truth.
"""

from __future__ import annotations

from enum import StrEnum


class DocumentStatus(StrEnum):
    UPLOADED = "uploaded"
    PROCESSING = "processing"
    DONE = "done"
    FAILED = "failed"
    NEEDS_REVIEW = "needs_review"


class StorageProvider(StrEnum):
    LOCAL = "local"
    CLOUDINARY = "cloudinary"


class BatchStatus(StrEnum):
    PROCESSING = "processing"
    DONE = "done"
    PARTIAL = "partial"
    FAILED = "failed"


class BatchItemStatus(StrEnum):
    PROCESSING = "processing"
    DONE = "done"
    DUPLICATE = "duplicate"
    FAILED = "failed"


class Direction(StrEnum):
    BOUGHT = "bought"
    SOLD = "sold"
    DEBIT = "debit"
    CREDIT = "credit"
    UNKNOWN = "unknown"


class DateSource(StrEnum):
    EXTRACTED = "extracted"
    INFERRED = "inferred"
    MISSING = "missing"


class DateSystem(StrEnum):
    """How a date string was written (BS = Bikram Sambat, AD = Gregorian)."""

    AD = "ad"
    BS = "bs"


class DateSystemHint(StrEnum):
    """Per-file / per-batch interpretation hint."""

    AUTO = "auto"
    AD = "ad"
    BS = "bs"


class DupStatus(StrEnum):
    UNIQUE = "unique"
    POSSIBLE_DUPLICATE = "possible_duplicate"
    CONFIRMED_DUPLICATE = "confirmed_duplicate"
    IGNORED = "ignored"


class TxnStatus(StrEnum):
    ACTIVE = "active"
    MERGED = "merged"


class DuplicateKind(StrEnum):
    FILE_EXACT = "file_exact"
    IMAGE_SIMILAR = "image_similar"
    ROW_EXACT = "row_exact"
    ROW_FUZZY = "row_fuzzy"


class CandidateStatus(StrEnum):
    PENDING = "pending"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"


class MergeKind(StrEnum):
    TRANSACTION = "transaction"
    ITEM = "item"
    DOCUMENT = "document"


class MergeSuggestionStatus(StrEnum):
    PENDING = "pending"
    APPLIED = "applied"
    DISMISSED = "dismissed"
    UNDONE = "undone"


class ExtractionStatus(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    DEAD = "dead"


class JobType(StrEnum):
    PROCESS_DOCUMENT = "process_document"
    REPROCESS_DOCUMENT = "reprocess_document"
    GENERATE_SUGGESTIONS = "generate_suggestions"


class ExtractionKind(StrEnum):
    CSV = "csv"
    EXCEL = "excel"
    PDF = "pdf"
    IMAGE = "image"
