"""PDF extraction: text tables first, OCR fallback for scanned pages."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from pathlib import Path

import pdfplumber
from pdf2image import convert_from_path
from pdf2image.exceptions import PDFInfoNotInstalledError

from app.core.exceptions import ExtractionError
from app.extractors.line_parser import parse_lines
from app.extractors.ocr.base import OcrEngine
from app.extractors.table_utils import detect_header, extract_table_rows
from app.extractors.types import ExtractorContext, RawExtraction, RawRow

logger = logging.getLogger(__name__)


def _clean_table(table: Sequence[Sequence[object]]) -> list[list[str]]:
    return [["" if cell is None else str(cell).strip() for cell in row] for row in table]


class PdfExtractor:
    name = "pdfplumber"

    def __init__(self, ocr_engine: OcrEngine | None = None) -> None:
        self.ocr_engine = ocr_engine

    def _ocr_pdf(self, path: Path, context: ExtractorContext) -> tuple[str, float]:
        if self.ocr_engine is None:
            raise ExtractionError("OCR engine is not configured")
        try:
            options: dict[str, object] = {
                "dpi": 220,
                "first_page": 1,
                "last_page": context.max_ocr_pages,
            }
            if context.poppler_path:
                options["poppler_path"] = context.poppler_path
            images = convert_from_path(path, **options)  # type: ignore[arg-type]
        except PDFInfoNotInstalledError as exc:
            raise ExtractionError(
                "Poppler is required for scanned PDFs (set POPPLER_PATH or use Docker)"
            ) from exc
        except Exception as exc:  # noqa: BLE001
            raise ExtractionError(f"Could not render PDF pages for OCR: {exc}") from exc

        texts: list[str] = []
        confidences: list[float] = []
        for image in images:
            result = self.ocr_engine.extract_text(image)
            texts.append(result.text)
            confidences.append(result.confidence)
        confidence = sum(confidences) / len(confidences) if confidences else 0.0
        return "\n".join(texts), confidence

    def extract(self, path: Path, context: ExtractorContext) -> RawExtraction:
        table_rows: list[RawRow] = []
        text_parts: list[str] = []
        warnings: list[str] = []
        metadata: dict[str, object] = {}
        line_no = 0
        page_count = 0

        try:
            with pdfplumber.open(path) as pdf:
                page_count = len(pdf.pages)
                for page in pdf.pages:
                    text = page.extract_text() or ""
                    text_parts.append(text)
                    try:
                        tables = page.extract_tables() or []
                    except Exception:  # noqa: BLE001 - pdfplumber can fail per page
                        tables = []
                        warnings.append("table extraction failed on a page")
                    for raw_table in tables:
                        table = _clean_table(raw_table)
                        header = detect_header(table)
                        if header is None:
                            continue
                        result = extract_table_rows(
                            table, header, start_line_no=line_no, confidence=0.85
                        )
                        for item in result.rows:
                            table_rows.append(
                                RawRow(
                                    line_no=int(item["line_no"]),
                                    values=dict(item["values"]),
                                    raw=dict(item["raw"]),
                                    confidence=float(item["confidence"]),
                                )
                            )
                            line_no += 1
                        if "document_total" not in metadata and result.summary_total:
                            metadata["document_total"] = result.summary_total
                        for item in result.rows:
                            values = item["values"]
                            if "document_date" not in metadata and values.get("date"):
                                metadata["document_date"] = values["date"]
                            if "external_ref" not in metadata and values.get("external_ref"):
                                metadata["external_ref"] = values["external_ref"]
        except ExtractionError:
            raise
        except Exception as exc:  # noqa: BLE001 - pdfminer errors
            raise ExtractionError(f"Could not read PDF file: {exc}") from exc

        full_text = "\n".join(text_parts).strip()
        parsed = parse_lines(full_text, base_confidence=0.7, start_line_no=line_no)
        for key, value in parsed.metadata.items():
            metadata.setdefault(key, value)

        if table_rows:
            metadata["page_count"] = page_count
            metadata["source"] = "text_tables"
            return RawExtraction(
                extractor_name=self.name,
                kind="pdf",
                rows=table_rows,
                metadata=metadata,
                text=full_text[:20000] if full_text else None,
                warnings=warnings,
            )

        if parsed.rows:
            metadata["page_count"] = page_count
            metadata["source"] = "text_lines"
            return RawExtraction(
                extractor_name=self.name,
                kind="pdf",
                rows=parsed.rows,
                metadata=metadata,
                text=full_text[:20000],
                warnings=warnings,
            )

        # Scanned PDF fallback.
        ocr_text, ocr_confidence = self._ocr_pdf(path, context)
        ocr_parsed = parse_lines(
            ocr_text,
            base_confidence=max(0.35, min(0.8, 0.35 + 0.5 * ocr_confidence)),
            start_line_no=line_no,
        )
        for key, value in ocr_parsed.metadata.items():
            metadata.setdefault(key, value)
        if not ocr_parsed.rows:
            raise ExtractionError("No transaction rows were found in the PDF (including OCR)")
        metadata["page_count"] = page_count
        metadata["source"] = "ocr"
        metadata["ocr_confidence"] = round(ocr_confidence, 4)
        return RawExtraction(
            extractor_name=self.name,
            kind="pdf",
            rows=ocr_parsed.rows,
            metadata=metadata,
            text=ocr_text[:20000],
            warnings=warnings,
        )
