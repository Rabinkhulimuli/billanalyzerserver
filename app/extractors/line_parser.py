"""Heuristic line parser for OCR and text-only PDF output."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.extractors.types import RawRow
from app.utils.text import clean_text

_DATE_LABEL = re.compile(
    r"(?i)\b(?:date|txn\s*date|bill\s*date|invoice\s*date|miti)\b"
    r"\s*[:#-]?\s*([0-9A-Za-z./,\- ]{4,30})"
)
_REF_LABEL = re.compile(
    r"(?i)\b(?:invoice|bill|receipt|voucher|ref|reference)\s*"
    r"(?:no\.?|number|#)?\s*[:#-]?\s*([A-Za-z0-9][A-Za-z0-9\-/]{1,40})"
)
_TOTAL_LABEL = re.compile(
    r"(?i)\b(?:grand\s+total|net\s+(?:amount|total)|total\s+amount|amount\s+due|total)\b"
    r"\s*[:#-]?\s*(?:rs\.?|npr|inr|₹|\$|€|£)?\s*([\d,]+(?:\.\d{1,2})?)"
)
_NUMBER = re.compile(r"^-?\d[\d,]*(?:\.\d+)?$")
_CURRENCY_CHARS = re.compile(r"[₹$€£]|\b(?:rs\.?|npr|inr|usd|eur|gbp)\b", re.IGNORECASE)
_LEADING_INDEX = re.compile(r"^\s*(?:\d{1,3}[.)\-:]\s*|[-*•·]\s*)")
_HEADER_HINTS = re.compile(
    r"(?i)\b(?:item|description|particulars|qty|quantity|rate|price|amount|total)\b"
)
_NON_ITEM_HINTS = re.compile(
    r"(?i)\b(?:thank\s+you|welcome|cash|change|balance|tax|vat|discount|sub\s*total|"
    r"grand\s+total|net\s+amount|invoice|bill\s+no|receipt|phone|tel|address|pan|"
    r"customer|date|time|cashier|served\s+by|www\.|@)\b"
)
_ADDRESS_HINTS = re.compile(
    r"(?i)\b(?:street|road|marg|ward|kathmandu|pokhara|lalitpur|bhaktapur)\b"
)


@dataclass(slots=True)
class LineParseResult:
    rows: list[RawRow] = field(default_factory=list)
    metadata: dict[str, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def _is_number(token: str) -> bool:
    return bool(_NUMBER.match(token.strip(".,;:")))


def _numeric_token(token: str) -> str:
    return token.strip(".,;:")


def _parse_item_line(line: str, line_no: int, confidence: float) -> RawRow | None:
    text = _LEADING_INDEX.sub("", clean_text(line))
    if not text:
        return None
    if _HEADER_HINTS.search(text) and not any(char.isdigit() for char in text):
        return None
    if _NON_ITEM_HINTS.search(text):
        return None

    stripped = _CURRENCY_CHARS.sub(" ", text)
    tokens = stripped.split()
    if len(tokens) < 2:
        return None

    numeric_tail: list[str] = []
    index = len(tokens) - 1
    while index >= 0 and _is_number(tokens[index]) and len(numeric_tail) < 3:
        numeric_tail.insert(0, _numeric_token(tokens[index]))
        index -= 1

    if not numeric_tail:
        return None

    item_tokens = tokens[: index + 1]
    # Drop a trailing "x"/"@" operator token.
    while item_tokens and item_tokens[-1].lower() in {"x", "@", "at", "rs", "npr"}:
        item_tokens.pop()
    item_name = clean_text(" ".join(item_tokens))
    if not item_name or not re.search(r"[A-Za-z\u0900-\u097F]", item_name):
        return None
    if len(item_name) < 2:
        return None
    if _ADDRESS_HINTS.search(item_name):
        return None

    values: dict[str, str] = {"item_name": item_name}
    if len(numeric_tail) >= 3:
        values["quantity"] = numeric_tail[-3]
        values["unit_price"] = numeric_tail[-2]
        values["line_total"] = numeric_tail[-1]
    elif len(numeric_tail) == 2:
        values["unit_price"] = numeric_tail[-2]
        values["line_total"] = numeric_tail[-1]
    else:
        values["line_total"] = numeric_tail[-1]

    return RawRow(
        line_no=line_no,
        values=values,
        raw={"line": text},
        confidence=confidence,
    )


def parse_lines(
    text: str,
    *,
    base_confidence: float = 0.55,
    start_line_no: int = 0,
) -> LineParseResult:
    """Parse OCR/PDF text into rows plus document-level metadata."""
    result = LineParseResult()
    line_no = start_line_no
    vendor: str | None = None

    for raw_line in (text or "").splitlines():
        line = clean_text(raw_line)
        if not line:
            continue

        date_match = _DATE_LABEL.search(line)
        if date_match and "document_date" not in result.metadata:
            result.metadata["document_date"] = date_match.group(1).strip()
        ref_match = _REF_LABEL.search(line)
        if ref_match and "external_ref" not in result.metadata:
            result.metadata["external_ref"] = ref_match.group(1).strip()
        total_match = _TOTAL_LABEL.search(line)
        if total_match and "document_total" not in result.metadata:
            result.metadata["document_total"] = total_match.group(1)

        if vendor is None:
            candidate = _LEADING_INDEX.sub("", line)
            if (
                2 <= len(candidate) <= 80
                and re.search(r"[A-Za-z\u0900-\u097F]", candidate)
                and not _NON_ITEM_HINTS.search(candidate)
                and not _DATE_LABEL.search(candidate)
                and not _TOTAL_LABEL.search(candidate)
                and not _is_number(candidate)
            ):
                vendor = candidate
                result.metadata["vendor"] = vendor

        row = _parse_item_line(line, line_no, base_confidence)
        if row is not None:
            result.rows.append(row)
            line_no += 1

    return result
