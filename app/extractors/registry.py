"""Pick an extractor for a sniffed MIME type."""

from __future__ import annotations

from app.core.enums import ExtractionKind
from app.core.exceptions import UnsupportedFileError
from app.extractors.base import Extractor
from app.extractors.csv_excel import CsvExcelExtractor
from app.extractors.image import ImageExtractor
from app.extractors.ocr.base import OcrEngine
from app.extractors.ocr.tesseract import TesseractOcrEngine
from app.extractors.openai_receipt import OpenAIReceiptExtractor
from app.extractors.pdf import PdfExtractor
from app.extractors.types import ExtractorContext
from app.utils.files import extraction_kind


def build_extractor(mime_type: str, context: ExtractorContext) -> Extractor:
    kind = extraction_kind(mime_type)
    if kind in {ExtractionKind.CSV, ExtractionKind.EXCEL}:
        return CsvExcelExtractor(kind=kind.value)
    if context.ai_extraction_enabled and kind in {ExtractionKind.PDF, ExtractionKind.IMAGE}:
        return OpenAIReceiptExtractor(
            mime_type=mime_type,
            api_key=context.openai_api_key,
            model=context.openai_model,
        )
    if kind is ExtractionKind.PDF:
        return PdfExtractor(ocr_engine=build_ocr_engine(context))
    if kind is ExtractionKind.IMAGE:
        return ImageExtractor(ocr_engine=build_ocr_engine(context))
    raise UnsupportedFileError(f"No extractor for MIME type {mime_type}")


def build_ocr_engine(context: ExtractorContext) -> OcrEngine:
    return TesseractOcrEngine(lang=context.ocr_lang, tesseract_cmd=context.tesseract_cmd)
