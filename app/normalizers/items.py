"""Item-name cleaning, unit-token standardisation and normalisation."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from app.utils.text import clean_text

_LEADING_JUNK = re.compile(r"^[\s\-–—*•·#]*(?:\d{1,3}[.)\-:]\s*)?")
_UNIT_PATTERN = re.compile(
    r"(?i)(?P<qty>\d+(?:[.,]\d+)?)\s*"
    r"(?P<unit>ml|millilit(?:er|re)s?|l|lt|ltr|lit(?:er|re)s?|"
    r"kg|kgs|kilogram(?:s)?|g|gm|gms|gram(?:s)?|mg|"
    r"pcs|pc|piece(?:s)?|nos?|units?|"
    r"pack(?:s|et)?|pkt|box(?:es)?|bottle(?:s)?|dozen|dz)\b"
)
_JUNK_CHARS = re.compile(r"[^\w\s%.,+\-/()]")

_UNIT_CANONICAL = {
    "ml": "ml",
    "milliliter": "ml",
    "millilitre": "ml",
    "milliliters": "ml",
    "millilitres": "ml",
    "l": "l",
    "lt": "l",
    "ltr": "l",
    "liter": "l",
    "litre": "l",
    "liters": "l",
    "litres": "l",
    "kg": "kg",
    "kgs": "kg",
    "kilogram": "kg",
    "kilograms": "kg",
    "g": "g",
    "gm": "g",
    "gms": "g",
    "gram": "g",
    "grams": "g",
    "mg": "mg",
    "pcs": "pcs",
    "pc": "pcs",
    "piece": "pcs",
    "pieces": "pcs",
    "no": "pcs",
    "nos": "pcs",
    "unit": "pcs",
    "units": "pcs",
    "pack": "pack",
    "packs": "pack",
    "packet": "pack",
    "pkt": "pack",
    "box": "box",
    "boxes": "box",
    "bottle": "bottle",
    "bottles": "bottle",
    "dozen": "dozen",
    "dz": "dozen",
}


@dataclass(slots=True, frozen=True)
class UnitToken:
    token: str
    canonical_unit: str
    amount: str


def clean_item_name(value: object) -> str:
    """Human-facing item name: tidy but preserve original casing."""
    text = unicodedata.normalize("NFKC", clean_text(value))
    text = _LEADING_JUNK.sub("", text)
    text = _JUNK_CHARS.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip(" ._-")
    return text


def find_unit_token(value: str) -> UnitToken | None:
    match = _UNIT_PATTERN.search(value)
    if not match:
        return None
    unit = _UNIT_CANONICAL.get(match.group("unit").lower())
    if unit is None:
        return None
    amount = match.group("qty").replace(",", ".")
    if amount.endswith(".0"):
        amount = amount[:-2]
    return UnitToken(token=f"{amount}{unit}", canonical_unit=unit, amount=amount)


def normalize_item_name(value: object) -> tuple[str, str | None]:
    """Return ``(normalized_name, unit_token)``.

    ``Coca Cola 500 ML`` becomes ``coca cola 500ml`` so that size variants never
    collide and unit spelling differences do not fragment the data.
    """
    text = clean_item_name(value)
    if not text:
        return "", None
    unit = find_unit_token(text)
    if unit is not None:
        text = _UNIT_PATTERN.sub(unit.token, text, count=1)
    lowered = text.lower()
    lowered = re.sub(r"\s+", " ", lowered).strip(" ._-")
    return lowered, unit.token if unit else None
