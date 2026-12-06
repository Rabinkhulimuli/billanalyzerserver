"""Structured vision extraction for receipt and invoice images/PDFs."""

from __future__ import annotations

import base64
import math
from io import BytesIO
from pathlib import Path

from openai import OpenAI, OpenAIError
from openai.types.responses import ResponseInputContentParam, ResponseInputParam
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from app.core.exceptions import ExtractionError
from app.extractors.types import ExtractorContext, RawExtraction, RawRow


class _ReceiptLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_name: str | None = Field(description="Product or service description as printed.")
    quantity: str | None = Field(description="Printed quantity, without guessing.")
    unit_price: str | None = Field(description="Printed per-unit price, without guessing.")
    line_total: str | None = Field(description="Printed total for this line, without guessing.")
    currency: str | None = Field(description="ISO 4217 currency code when identifiable.")
    date: str | None = Field(description="Date printed on this line, if any.")
    external_ref: str | None = Field(description="Reference specific to this line, if any.")
    confidence: float = Field(description="Confidence from 0 to 1 in this line's extraction.")
    evidence: str | None = Field(description="Short verbatim snippet supporting this line.")


class _ReceiptExtraction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    vendor: str | None
    document_date: str | None
    document_total: str | None
    currency: str | None
    external_ref: str | None
    vendor_evidence: str | None
    document_date_evidence: str | None
    document_total_evidence: str | None
    currency_evidence: str | None
    external_ref_evidence: str | None
    rows: list[_ReceiptLine]


class OpenAIReceiptExtractor:
    """Extract receipt/invoice fields from a single image or PDF."""

    name = "openai_vision"

    _SYSTEM_PROMPT = (
        "You extract structured transaction data from receipts and invoices. "
        "Use only information visible in the document; never invent or calculate "
        "a value that is not printed. Preserve item descriptions in their original "
        "language. Keep item descriptions separate from quantities, prices, dates, "
        "and reference numbers. Include product/service lines and explicit line-level "
        "charges or discounts, but exclude subtotal, tax-summary, and grand-total "
        "summary rows to avoid double counting. Use null for unknown fields. Return "
        "currency only as an ISO 4217 code when the printed symbol/code identifies it "
        "unambiguously. Evidence must be a short verbatim snippet from the document."
    )

    def __init__(
        self,
        *,
        mime_type: str,
        api_key: SecretStr | None,
        model: str,
    ) -> None:
        self.mime_type = mime_type
        self.api_key = api_key
        self.model = model

    def _input_file(self, path: Path) -> ResponseInputContentParam:
        content = path.read_bytes()
        encoded = base64.b64encode(content).decode("ascii")
        return {
            "type": "input_file",
            "filename": path.name,
            "file_data": f"data:application/pdf;base64,{encoded}",
        }

    def _input_image(self, path: Path) -> ResponseInputContentParam:
        try:
            with Image.open(path) as source:
                image = source.convert("RGB")
        except (UnidentifiedImageError, OSError) as exc:
            raise ExtractionError(f"Could not read image for AI extraction: {exc}") from exc

        buffer = BytesIO()
        image.save(buffer, format="PNG")
        encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
        return {
            "type": "input_image",
            "image_url": f"data:image/png;base64,{encoded}",
            "detail": "high",
        }

    def extract(self, path: Path, context: ExtractorContext) -> RawExtraction:
        api_key = self.api_key or context.openai_api_key
        if api_key is None or not api_key.get_secret_value().strip():
            raise ExtractionError(
                "AI extraction is enabled but OPENAI_API_KEY is not configured"
            )

        if self.mime_type == "application/pdf":
            file_content = self._input_file(path)
        elif self.mime_type.startswith("image/"):
            file_content = self._input_image(path)
        else:
            raise ExtractionError(
                f"OpenAI receipt extraction does not support MIME type {self.mime_type}"
            )

        messages: ResponseInputParam = [
            {"role": "system", "content": self._SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {
                        "type": "input_text",
                        "text": (
                            "Extract document metadata and each transaction line "
                            "from this receipt or invoice."
                        ),
                    },
                    file_content,
                ],
            },
        ]
        try:
            with OpenAI(
                api_key=api_key.get_secret_value(),
                timeout=60.0,
                max_retries=2,
            ) as client:
                response = client.responses.parse(
                    model=self.model or context.openai_model,
                    input=messages,
                    text_format=_ReceiptExtraction,
                )
        except OpenAIError as exc:
            raise ExtractionError(
                f"OpenAI receipt extraction failed ({type(exc).__name__})"
            ) from exc

        parsed = response.output_parsed
        if parsed is None:
            raise ExtractionError("OpenAI returned no structured receipt extraction")
        if not parsed.rows:
            raise ExtractionError("OpenAI found no transaction rows in the document")

        rows = [
            RawRow(
                line_no=index,
                values={
                    "item_name": line.item_name,
                    "quantity": line.quantity,
                    "unit_price": line.unit_price,
                    "line_total": line.line_total,
                    "currency": line.currency,
                    "date": line.date,
                    "external_ref": line.external_ref or parsed.external_ref,
                },
                raw={"evidence": line.evidence or ""},
                confidence=(
                    min(0.85, max(0.0, line.confidence))
                    if math.isfinite(line.confidence)
                    else 0.0
                ),
            )
            for index, line in enumerate(parsed.rows)
        ]
        metadata = {
            "source": self.name,
            "ai_model": self.model or context.openai_model,
            "vendor": parsed.vendor,
            "document_date": parsed.document_date,
            "document_total": parsed.document_total,
            "currency": parsed.currency,
            "external_ref": parsed.external_ref,
            "evidence": {
                "vendor": parsed.vendor_evidence,
                "document_date": parsed.document_date_evidence,
                "document_total": parsed.document_total_evidence,
                "currency": parsed.currency_evidence,
                "external_ref": parsed.external_ref_evidence,
            },
        }
        return RawExtraction(
            extractor_name=self.name,
            kind="pdf" if self.mime_type == "application/pdf" else "image",
            rows=rows,
            metadata=metadata,
            text="\n".join(row.raw["evidence"] for row in rows)[:20000],
        )
