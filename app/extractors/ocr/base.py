"""OCR engine interface (swap Tesseract for PaddleOCR or a vision API later)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from PIL import Image


@dataclass(slots=True, frozen=True)
class OcrResult:
    text: str
    confidence: float
    engine: str


@runtime_checkable
class OcrEngine(Protocol):
    name: str

    def extract_text(self, image: Image.Image) -> OcrResult:
        """Run OCR on a prepared PIL image."""
        ...
