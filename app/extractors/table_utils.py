"""Reusable table/header detection for CSV, Excel and PDF tables."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from rapidfuzz import fuzz

from app.utils.text import clean_text

CANONICAL_FIELDS = (
    "item_name",
    "quantity",
    "unit_price",
    "line_total",
    "date",
    "debit",
    "credit",
    "external_ref",
    "direction",
)

SYNONYMS: dict[str, tuple[str, ...]] = {
    "item_name": (
        "item",
        "item name",
        "items",
        "description",
        "particulars",
        "particular",
        "product",
        "product name",
        "goods",
        "details",
        "narration",
        "transaction description",
        "name",
    ),
    "quantity": ("qty", "quantity", "qnty", "units", "unit", "pcs", "nos", "pieces"),
    "unit_price": (
        "rate",
        "unit price",
        "price",
        "unit rate",
        "mrp",
        "per unit",
        "unit cost",
    ),
    "line_total": (
        "amount",
        "total",
        "line total",
        "value",
        "net amount",
        "amount rs",
        "total amount",
        "grand total",
        "line amount",
    ),
    "date": (
        "date",
        "txn date",
        "transaction date",
        "bill date",
        "invoice date",
        "miti",
        "date ad",
        "date bs",
        "value date",
    ),
    "debit": ("debit", "dr", "debit amount", "withdrawal", "paid out", "expense"),
    "credit": ("credit", "cr", "credit amount", "deposit", "received", "income"),
    "external_ref": (
        "ref",
        "reference",
        "invoice no",
        "invoice number",
        "bill no",
        "bill number",
        "voucher no",
        "voucher number",
        "txn id",
        "transaction id",
        "receipt no",
        "receipt number",
        "challan no",
    ),
    "direction": ("direction", "type", "dr cr", "dr/cr", "transaction type"),
}

_FIELD_WEIGHTS = {
    "item_name": 4,
    "line_total": 4,
    "debit": 3,
    "credit": 3,
    "date": 3,
    "unit_price": 2,
    "quantity": 2,
    "external_ref": 1,
    "direction": 1,
}

_SUMMARY_ROW = re.compile(
    r"(?i)^\s*(?:grand\s+total|sub\s*total|total|balance\s+(?:b/f|c/f)|carried\s+forward|"
    r"opening\s+balance|closing\s+balance|net\s+total)\b"
)
_TOTAL_WORDS = re.compile(r"(?i)\b(?:grand\s+total|total|net\s+total)\b")


@dataclass(slots=True)
class HeaderDetection:
    header_index: int
    mapping: dict[str, int]
    score: int


@dataclass(slots=True)
class TableResult:
    rows: list[dict[str, Any]] = field(default_factory=list)
    summary_total: str | None = None
    header: HeaderDetection | None = None
    warnings: list[str] = field(default_factory=list)


def normalize_header(value: object) -> str:
    text = clean_text(value).lower()
    text = re.sub(r"[^a-z0-9/ ]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def map_header_cell(value: object) -> str | None:
    """Map one header cell to a canonical field."""
    text = normalize_header(value)
    if not text:
        return None

    if re.search(r"\b(?:grand\s+total|sub\s*total)\b", text):
        return "line_total"
    if re.search(r"\bdebit\b|\bdr\b", text):
        return "debit"
    if re.search(r"\bcredit\b|\bcr\b", text):
        return "credit"
    if re.search(r"\b(?:total\s+price|line\s+total|total\s+amount|amount|total|value)\b", text):
        return "line_total"
    if re.search(r"\b(?:rate|unit\s+price|price|unit\s+rate|mrp)\b", text):
        return "unit_price"
    if re.search(r"\b(?:invoice|bill|voucher|receipt|challan)\s*(?:no|number|#)?\b", text):
        return "external_ref"
    if re.search(r"\b(?:ref|reference)\b", text):
        return "external_ref"

    best_field: str | None = None
    best_score = 0.0
    for canonical, synonyms in SYNONYMS.items():
        for synonym in synonyms:
            if text == synonym:
                return canonical
            score = float(fuzz.token_set_ratio(text, synonym))
            if score > best_score:
                best_score = score
                best_field = canonical
    if best_score >= 86:
        return best_field
    return None


def detect_header(
    table: Sequence[Sequence[object]], *, max_scan: int = 20
) -> HeaderDetection | None:
    """Find the most likely header row in the first ``max_scan`` rows."""
    best: HeaderDetection | None = None
    for index, row in enumerate(table[:max_scan]):
        mapping: dict[str, int] = {}
        for column, cell in enumerate(row):
            field = map_header_cell(cell)
            if field and field not in mapping:
                mapping[field] = column
        if not mapping:
            continue
        if (
            "item_name" not in mapping
            and "line_total" not in mapping
            and not ("debit" in mapping or "credit" in mapping)
        ):
            continue
        score = sum(_FIELD_WEIGHTS.get(field, 1) for field in mapping)
        if len(mapping) < 2:
            continue
        candidate = HeaderDetection(header_index=index, mapping=mapping, score=score)
        if best is None or candidate.score > best.score:
            best = candidate
    return best


def _row_text(row: Sequence[object]) -> str:
    return " ".join(clean_text(value) for value in row if clean_text(value))


def extract_table_rows(
    table: Sequence[Sequence[object]],
    header: HeaderDetection,
    *,
    start_line_no: int = 0,
    confidence: float = 0.9,
) -> TableResult:
    """Convert a detected table into raw canonical rows."""
    result = TableResult(header=header)
    line_no = start_line_no
    headers = table[header.header_index]
    raw_headers = [clean_text(cell) for cell in headers]

    for row in table[header.header_index + 1 :]:
        raw_values = [clean_text(value) for value in row]
        if not any(raw_values):
            continue
        non_empty = [
            (headers[i] if i < len(headers) else "", raw_values[i])
            for i in range(len(raw_values))
            if raw_values[i]
        ]
        text = _row_text(row)

        if _SUMMARY_ROW.search(text) and len(non_empty) <= 4:
            if result.summary_total is None and _TOTAL_WORDS.search(text):
                for _, value in non_empty:
                    if re.search(r"\d", value):
                        result.summary_total = value
            continue

        values: dict[str, Any] = {}
        raw: dict[str, str] = {}
        for field_name, column in header.mapping.items():
            if column < len(raw_values):
                value = raw_values[column]
                if value:
                    values[field_name] = value
                    raw[raw_headers[column] if column < len(raw_headers) else str(column)] = value

        if not values:
            continue
        if not values.get("item_name") and not (
            values.get("line_total") or values.get("debit") or values.get("credit")
        ):
            continue

        values["_line_no"] = line_no
        result.rows.append(
            {
                "line_no": line_no,
                "values": values,
                "raw": raw,
                "confidence": confidence,
            }
        )
        line_no += 1

    return result


def first_metadata_value(
    table: Sequence[Sequence[object]], patterns: tuple[str, ...]
) -> str | None:
    """Find the first value matching any regex after a label in a document table."""
    for row in table[:15]:
        for index, cell in enumerate(row):
            text = clean_text(cell)
            for pattern in patterns:
                if re.search(pattern, text, re.IGNORECASE):
                    for candidate in row[index + 1 :]:
                        value = clean_text(candidate)
                        if value:
                            return value
    return None
