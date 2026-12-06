"""Extractor interface."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol, runtime_checkable

from app.extractors.types import ExtractorContext, RawExtraction


@runtime_checkable
class Extractor(Protocol):
    name: str

    def extract(self, path: Path, context: ExtractorContext) -> RawExtraction:
        """Extract raw rows and metadata from a file. Pure w.r.t. the database."""
        ...
