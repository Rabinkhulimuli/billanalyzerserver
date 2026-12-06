"""Text helpers shared by extractors and normalizers."""

from __future__ import annotations

import re
import unicodedata

_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
_WHITESPACE = re.compile(r"\s+")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def normalize_digits(value: str) -> str:
    return value.translate(_DEVANAGARI_DIGITS)


def collapse_whitespace(value: str) -> str:
    return _WHITESPACE.sub(" ", value).strip()


def clean_text(value: object) -> str:
    """NFKC-normalise, drop control characters and collapse whitespace."""
    if value is None:
        return ""
    text = unicodedata.normalize("NFKC", str(value))
    text = _CONTROL.sub(" ", text)
    return collapse_whitespace(text)


def is_blank_row(values: list[object]) -> bool:
    return all(clean_text(value) == "" for value in values)
