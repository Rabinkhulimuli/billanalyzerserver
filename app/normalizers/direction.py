"""Direction inference for ledger and invoice rows."""

from __future__ import annotations

import re

from app.core.enums import Direction

_DEBIT_WORDS = re.compile(
    r"(?i)\b(?:debit|dr|withdraw(?:al)?|paid(?:\s+out)?|payment\s+out|expense|expenses)\b"
)
_CREDIT_WORDS = re.compile(
    r"(?i)\b(?:credit|cr|deposit|received|receipt|income|gain(?:s)?|profit(?:s)?|payment\s+in)\b"
)
_SOLD_WORDS = re.compile(r"(?i)\b(?:sold|sale|sales|revenue)\b")
_BOUGHT_WORDS = re.compile(
    r"(?i)\b(?:purchased?|bought|procurement|supplier\s+bill|purchase\s+bill)\b"
)

_EXPLICIT_MAP = {
    "debit": Direction.DEBIT,
    "dr": Direction.DEBIT,
    "withdrawal": Direction.DEBIT,
    "w/d": Direction.DEBIT,
    "credit": Direction.CREDIT,
    "cr": Direction.CREDIT,
    "deposit": Direction.CREDIT,
    "sold": Direction.SOLD,
    "sale": Direction.SOLD,
    "sales": Direction.SOLD,
    "bought": Direction.BOUGHT,
    "purchase": Direction.BOUGHT,
    "purchased": Direction.BOUGHT,
    "expense": Direction.DEBIT,
    "income": Direction.CREDIT,
}

_VALID_HINTS = {
    Direction.BOUGHT,
    Direction.SOLD,
    Direction.DEBIT,
    Direction.CREDIT,
}


def direction_from_value(value: object) -> Direction | None:
    if value is None:
        return None
    text = str(value).strip().lower()
    if not text:
        return None
    if text in _EXPLICIT_MAP:
        return _EXPLICIT_MAP[text]
    if _DEBIT_WORDS.search(text):
        return Direction.DEBIT
    if _CREDIT_WORDS.search(text):
        return Direction.CREDIT
    if _SOLD_WORDS.search(text):
        return Direction.SOLD
    if _BOUGHT_WORDS.search(text):
        return Direction.BOUGHT
    return None


def infer_direction(
    *,
    item_name: str = "",
    explicit: object = None,
    debit_present: bool = False,
    credit_present: bool = False,
    hint: str | None = None,
) -> Direction:
    """Resolve a row's direction.

    Priority: explicit column > debit/credit columns > upload hint > keywords.
    Unmarked rows default to bought; conflicting debit and credit values remain unknown.
    """
    explicit_direction = direction_from_value(explicit)
    if explicit_direction is not None:
        return explicit_direction

    if debit_present and credit_present:
        return Direction.UNKNOWN
    if debit_present:
        return Direction.DEBIT
    if credit_present:
        return Direction.CREDIT

    if hint:
        try:
            hinted = Direction(hint.lower())
        except ValueError:
            hinted = Direction.UNKNOWN
        if hinted in _VALID_HINTS:
            return hinted

    text = item_name or ""
    if _SOLD_WORDS.search(text):
        return Direction.SOLD
    if _BOUGHT_WORDS.search(text):
        return Direction.BOUGHT
    if _DEBIT_WORDS.search(text):
        return Direction.DEBIT
    if _CREDIT_WORDS.search(text):
        return Direction.CREDIT
    return Direction.BOUGHT
