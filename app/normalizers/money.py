"""Money and quantity parsing. All money is Decimal, never float."""

from __future__ import annotations

import re
import unicodedata
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

MONEY_QUANT = Decimal("0.01")
QTY_QUANT = Decimal("0.001")

_CURRENCY_TOKENS = re.compile(r"(?i)(?:npr|inr|usd|eur|gbp|rs\.?|रु\.?|₹|\$|€|£)\s*")
_TRAILING_JUNK = re.compile(r"(?:/-|/\-|—|-)\s*$")
_NON_NUMERIC = re.compile(r"[^0-9,.\-]")
_DECIMAL_COMMA = re.compile(r"^\d{1,3}(?:\.\d{3})*,\d{1,2}$")


def _clean_money_text(value: object) -> tuple[str, bool]:
    if value is None:
        return "", False
    if isinstance(value, bool):
        return "", False
    text = unicodedata.normalize("NFKC", str(value)).strip()
    if not text:
        return "", False
    text = text.translate(str.maketrans("०१२३४५६७८९", "0123456789"))
    negative = False
    if text.startswith("(") and text.endswith(")"):
        negative = True
        text = text[1:-1]
    if text.startswith("−") or text.startswith("–") or text.startswith("—"):
        negative = True
        text = text[1:]
    if text.endswith("-") and not text.endswith("/-"):
        negative = True
        text = text[:-1]
    if text.startswith("-"):
        negative = True
        text = text[1:]
    text = _CURRENCY_TOKENS.sub("", text)
    text = _TRAILING_JUNK.sub("", text)
    text = text.replace(" ", "").replace("\u00a0", "").replace("'", "")
    return text, negative


def _normalise_separators(text: str) -> str:
    """Turn localised separators into a plain ``1234.56`` string."""
    if "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            # 1.234,56 -> 1234.56
            return text.replace(".", "").replace(",", ".")
        return text.replace(",", "")
    if "," in text:
        if _DECIMAL_COMMA.match(text):
            return text.replace(".", "").replace(",", ".")
        groups = text.split(",")
        if len(groups) > 1 and all(len(group) == 3 for group in groups[1:]):
            return "".join(groups)
        return text.replace(",", ".")
    return text


def parse_money(value: object) -> Decimal | None:
    """Parse ``Rs 1,234.50``, ``(500)``, ``₹ 99`` etc. into a 2dp Decimal."""
    text, negative = _clean_money_text(value)
    if not text:
        return None
    text = _normalise_separators(text)
    text = _NON_NUMERIC.sub("", text)
    if text in {"", ".", "-"}:
        return None
    try:
        amount = Decimal(text)
    except InvalidOperation:
        return None
    if negative:
        amount = -amount
    try:
        return amount.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return None


def parse_quantity(value: object) -> Decimal | None:
    """Parse quantities into a 3dp Decimal."""
    text, negative = _clean_money_text(value)
    if not text:
        return None
    text = _normalise_separators(text)
    text = _NON_NUMERIC.sub("", text)
    if text in {"", ".", "-"}:
        return None
    try:
        quantity = Decimal(text)
    except InvalidOperation:
        return None
    if negative:
        quantity = -quantity
    try:
        return quantity.quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return None


def quantize_money(value: Decimal | None) -> Decimal | None:
    if value is None:
        return None
    return value.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def quantize_quantity(value: Decimal | None) -> Decimal | None:
    if value is None:
        return None
    return value.quantize(QTY_QUANT, rounding=ROUND_HALF_UP)


def money_text(value: Decimal | None) -> str:
    """Stable money representation for fingerprints."""
    return "∅" if value is None else f"{value:.2f}"


def quantity_text(value: Decimal | None) -> str:
    return "∅" if value is None else f"{value:.3f}"


def detect_currency(text: str, default: str = "NPR") -> str:
    lowered = text.lower()
    if "₹" in text or re.search(r"\b(?:npr|रु)\b", lowered):
        return "NPR"
    if "$" in text or re.search(r"\busd\b", lowered):
        return "USD"
    if "€" in text or re.search(r"\beur\b", lowered):
        return "EUR"
    if "£" in text or re.search(r"\bgbp\b", lowered):
        return "GBP"
    if re.search(r"\binr\b", lowered):
        return "INR"
    return default
