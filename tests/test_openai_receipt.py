"""OpenAI receipt extraction request and output mapping tests."""

from __future__ import annotations

import base64
import uuid
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image
from pydantic import SecretStr

from app.core.exceptions import ExtractionError
from app.extractors import openai_receipt
from app.extractors.openai_receipt import (
    OpenAIReceiptExtractor,
    _ReceiptExtraction,
    _ReceiptLine,
)
from app.extractors.registry import build_extractor
from app.extractors.types import ExtractorContext
from app.normalizers.transactions import NormalizationOptions, normalize_extraction


def _parsed_receipt() -> _ReceiptExtraction:
    return _ReceiptExtraction(
        vendor="Example Shop",
        document_date="2026-03-01",
        document_total="12.50",
        currency="USD",
        external_ref="R-123",
        vendor_evidence="Example Shop",
        document_date_evidence="2026-03-01",
        document_total_evidence="Total 12.50",
        currency_evidence="USD",
        external_ref_evidence="Receipt R-123",
        rows=[
            _ReceiptLine(
                item_name="Coffee",
                quantity="2",
                unit_price="6.25",
                line_total="12.50",
                currency="USD",
                date="2026-03-01",
                external_ref=None,
                confidence=0.98,
                evidence="Coffee 2 x 6.25 12.50",
            )
        ],
    )


def _mock_openai(monkeypatch, parsed: _ReceiptExtraction) -> dict[str, object]:
    request: dict[str, object] = {}

    class FakeResponses:
        def parse(self, **kwargs: object) -> SimpleNamespace:
            request.update(kwargs)
            return SimpleNamespace(output_parsed=parsed)

    class FakeOpenAI:
        def __init__(self, **kwargs: object) -> None:
            request["client_options"] = kwargs
            self.responses = FakeResponses()

        def __enter__(self) -> FakeOpenAI:
            return self

        def __exit__(
            self, _exc_type: object, _exc: object, _traceback: object
        ) -> None:
            request["client_exit"] = (_exc_type, _exc, _traceback)

    monkeypatch.setattr(openai_receipt, "OpenAI", FakeOpenAI)
    return request


def test_image_extraction_builds_vision_request_and_maps_output(
    monkeypatch, tmp_path: Path
) -> None:
    request = _mock_openai(monkeypatch, _parsed_receipt())
    image_path = tmp_path / "receipt.bmp"
    Image.new("RGB", (4, 4), color="white").save(image_path)
    extractor = OpenAIReceiptExtractor(
        mime_type="image/bmp",
        api_key=SecretStr("test-key"),
        model="gpt-4.1-mini",
    )

    result = extractor.extract(image_path, ExtractorContext())

    request_input = request["input"]
    assert isinstance(request_input, list)
    user_message = request_input[1]
    assert isinstance(user_message, dict)
    content = user_message["content"]
    assert isinstance(content, list)
    image_input = content[1]
    assert isinstance(image_input, dict)
    image_url = image_input["image_url"]
    assert isinstance(image_url, str)
    image_data = image_url.split(",", maxsplit=1)[1]
    assert base64.b64decode(image_data).startswith(b"\x89PNG")
    assert image_input["detail"] == "high"
    assert request["text_format"] is _ReceiptExtraction
    assert result.extractor_name == "openai_vision"
    assert result.kind == "image"
    assert result.rows[0].values["item_name"] == "Coffee"
    assert result.rows[0].values["currency"] == "USD"
    assert result.rows[0].values["external_ref"] == "R-123"
    assert result.rows[0].raw["evidence"] == "Coffee 2 x 6.25 12.50"
    assert result.rows[0].confidence == 0.85
    assert result.metadata["external_ref"] == "R-123"
    assert request["client_exit"] == (None, None, None)


def test_pdf_extraction_sends_base64_pdf(
    monkeypatch, tmp_path: Path
) -> None:
    request = _mock_openai(monkeypatch, _parsed_receipt())
    pdf_path = tmp_path / "receipt.pdf"
    pdf_path.write_bytes(b"%PDF-test-content")
    extractor = OpenAIReceiptExtractor(
        mime_type="application/pdf",
        api_key=SecretStr("test-key"),
        model="gpt-4.1-mini",
    )

    result = extractor.extract(pdf_path, ExtractorContext())

    request_input = request["input"]
    assert isinstance(request_input, list)
    user_message = request_input[1]
    assert isinstance(user_message, dict)
    content = user_message["content"]
    assert isinstance(content, list)
    file_input = content[1]
    assert isinstance(file_input, dict)
    data_url = file_input["file_data"]
    assert isinstance(data_url, str)
    assert file_input["filename"] == "receipt.pdf"
    assert base64.b64decode(data_url.split(",", maxsplit=1)[1]) == b"%PDF-test-content"
    assert result.kind == "pdf"


def test_extracted_values_flow_through_existing_normalization(
    monkeypatch, tmp_path: Path
) -> None:
    _mock_openai(monkeypatch, _parsed_receipt())
    image_path = tmp_path / "receipt.png"
    Image.new("RGB", (2, 2), color="white").save(image_path)
    extractor = OpenAIReceiptExtractor(
        mime_type="image/png",
        api_key=SecretStr("test-key"),
        model="gpt-4.1-mini",
    )
    raw = extractor.extract(image_path, ExtractorContext())

    normalized = normalize_extraction(
        raw,
        NormalizationOptions(user_id=uuid.uuid4(), default_currency="NPR"),
    )

    assert len(normalized) == 1
    assert normalized[0].item_name == "Coffee"
    assert normalized[0].quantity == Decimal("2")
    assert normalized[0].line_total == Decimal("12.50")
    assert normalized[0].currency == "USD"
    assert normalized[0].external_ref == "R-123"


def test_missing_api_key_fails_before_provider_request(tmp_path: Path) -> None:
    image_path = tmp_path / "receipt.png"
    Image.new("RGB", (2, 2), color="white").save(image_path)
    extractor = OpenAIReceiptExtractor(
        mime_type="image/png",
        api_key=None,
        model="gpt-4.1-mini",
    )

    with pytest.raises(ExtractionError, match="OPENAI_API_KEY is not configured"):
        extractor.extract(image_path, ExtractorContext())


@pytest.mark.parametrize("mime_type", ["image/png", "application/pdf"])
def test_registry_selects_ai_extractor_only_when_enabled(mime_type: str) -> None:
    enabled = ExtractorContext(
        ai_extraction_enabled=True,
        openai_api_key=SecretStr("test-key"),
    )
    disabled = ExtractorContext()

    assert build_extractor(mime_type, enabled).name == "openai_vision"
    assert build_extractor(mime_type, disabled).name != "openai_vision"
