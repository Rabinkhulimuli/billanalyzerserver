"""Tesseract OCR engine."""

from __future__ import annotations

import logging

import pytesseract
from PIL import Image
from pytesseract import Output, TesseractError, TesseractNotFoundError

from app.core.exceptions import ExtractionError
from app.extractors.ocr.base import OcrResult

logger = logging.getLogger(__name__)


class TesseractOcrEngine:
    name = "tesseract"

    def __init__(self, lang: str = "eng", tesseract_cmd: str | None = None) -> None:
        self.lang = lang or "eng"
        if tesseract_cmd:
            pytesseract.pytesseract.tesseract_cmd = tesseract_cmd

    def _run(self, image: Image.Image, lang: str) -> tuple[str, float]:
        data = pytesseract.image_to_data(
            image, lang=lang, config="--psm 6", output_type=Output.DICT
        )
        confidences = [
            float(value)
            for value, word in zip(data.get("conf", []), data.get("text", []), strict=False)
            if word and word.strip() and value not in {"-1", "-1.0"}
        ]
        average = sum(confidences) / len(confidences) if confidences else 0.0
        text = pytesseract.image_to_string(image, lang=lang, config="--psm 6")
        return text, max(0.0, min(1.0, average / 100.0))

    def extract_text(self, image: Image.Image) -> OcrResult:
        try:
            try:
                text, confidence = self._run(image, self.lang)
            except TesseractError:
                if "+" not in self.lang and self.lang != "eng":
                    raise
                logger.warning("OCR language %s unavailable; retrying with eng", self.lang)
                text, confidence = self._run(image, "eng")
        except TesseractNotFoundError as exc:
            raise ExtractionError(
                "Tesseract is not installed or TESSERACT_CMD is not configured"
            ) from exc
        except TesseractError as exc:
            raise ExtractionError(f"Tesseract OCR failed: {exc}") from exc
        return OcrResult(text=text, confidence=confidence, engine=self.name)


def build_tesseract(lang: str, tesseract_cmd: str | None) -> TesseractOcrEngine:
    return TesseractOcrEngine(lang=lang, tesseract_cmd=tesseract_cmd)
