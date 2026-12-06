"""Image extraction: preprocessing, OCR, line parsing and perceptual hash."""

from __future__ import annotations

import logging
from pathlib import Path

import imagehash
from PIL import Image, UnidentifiedImageError

from app.core.exceptions import ExtractionError
from app.extractors.line_parser import parse_lines
from app.extractors.ocr.base import OcrEngine
from app.extractors.ocr.preprocess import preprocess_for_ocr
from app.extractors.types import ExtractorContext, RawExtraction

logger = logging.getLogger(__name__)


class ImageExtractor:
    name = "image_ocr"

    def __init__(self, ocr_engine: OcrEngine) -> None:
        self.ocr_engine = ocr_engine

    def extract(self, path: Path, context: ExtractorContext) -> RawExtraction:
        try:
            with Image.open(path) as source:
                image = source.convert("RGB")
        except (UnidentifiedImageError, OSError) as exc:
            raise ExtractionError(f"Could not read image: {exc}") from exc

        try:
            perceptual_hash = str(imagehash.phash(image))
        except Exception:  # noqa: BLE001 - hashing must never block extraction
            perceptual_hash = None

        prepared = preprocess_for_ocr(image)
        ocr = self.ocr_engine.extract_text(prepared)
        if not ocr.text.strip():
            raise ExtractionError("OCR produced no text for this image")

        base_confidence = max(0.3, min(0.85, 0.3 + 0.6 * ocr.confidence))
        parsed = parse_lines(ocr.text, base_confidence=base_confidence)
        if not parsed.rows:
            raise ExtractionError("No transaction rows could be parsed from the image")

        metadata: dict[str, object] = dict(parsed.metadata)
        metadata["phash"] = perceptual_hash
        metadata["ocr_confidence"] = round(ocr.confidence, 4)
        metadata["source"] = "image_ocr"
        return RawExtraction(
            extractor_name=self.name,
            kind="image",
            rows=parsed.rows,
            metadata=metadata,
            text=ocr.text[:20000],
            warnings=[],
        )
