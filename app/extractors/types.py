"""JSON-serialisable extraction output shared by extractors and normalizer."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from pydantic import SecretStr


@dataclass(slots=True)
class RawRow:
    line_no: int
    values: dict[str, Any]
    raw: dict[str, str] = field(default_factory=dict)
    confidence: float = 0.8

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class RawExtraction:
    extractor_name: str
    kind: str
    rows: list[RawRow] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    text: str | None = None
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "extractor_name": self.extractor_name,
            "kind": self.kind,
            "rows": [row.to_dict() for row in self.rows],
            "metadata": self.metadata,
            "text": self.text,
            "warnings": self.warnings,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RawExtraction:
        rows = [
            RawRow(
                line_no=int(row.get("line_no", index)),
                values=dict(row.get("values") or {}),
                raw=dict(row.get("raw") or {}),
                confidence=float(row.get("confidence", 0.8)),
            )
            for index, row in enumerate(data.get("rows") or [])
        ]
        return cls(
            extractor_name=str(data.get("extractor_name", "unknown")),
            kind=str(data.get("kind", "unknown")),
            rows=rows,
            metadata=dict(data.get("metadata") or {}),
            text=data.get("text"),
            warnings=list(data.get("warnings") or []),
        )


@dataclass(slots=True)
class ExtractorContext:
    ocr_lang: str = "eng+nep"
    tesseract_cmd: str | None = None
    poppler_path: str | None = None
    max_ocr_pages: int = 20
    ai_extraction_enabled: bool = False
    openai_api_key: SecretStr | None = None
    openai_model: str = "gpt-4.1-mini"
