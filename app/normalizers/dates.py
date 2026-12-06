"""Date parsing: English AD and Nepali Bikram Sambat (BS)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from dateutil import parser as dateutil_parser

from app.core.enums import DateSystem
from app.utils.text import clean_text, normalize_digits

_BS_MARKER = re.compile(r"(?i)(?:\bB\.?\s?S\.?\b|\bBikram\b|बि\.?\s?सं\.?|वि\.?\s?सं\.?)")
_AD_MARKER = re.compile(r"(?i)(?:\bA\.?\s?D\.?\b|\bGregorian\b|ई\.?\s?सं\.?)")
_WEEKDAYS = re.compile(
    r"(?i)\b(?:sunday|monday|tuesday|wednesday|thursday|friday|saturday|"
    r"आइतबार|सोमबार|मंगलबार|बुधबार|बिहीबार|शुक्रबार|शनिबार)\b"
)
_TIME_SUFFIX = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?(?:\s?[APap][Mm])?\b")
_TRAILING_TZ = re.compile(r"(?:\+|\-)\d{2}:?\d{2}$")

_BS_MONTHS: dict[str, int] = {
    "baishakh": 1,
    "baisakh": 1,
    "बैशाख": 1,
    "jestha": 2,
    "jetha": 2,
    "जेठ": 2,
    "asar": 3,
    "ashad": 3,
    "असार": 3,
    "shrawan": 4,
    "sawan": 4,
    "saun": 4,
    "साउन": 4,
    "श्रावण": 4,
    "bhadra": 5,
    "bhadau": 5,
    "भदौ": 5,
    "ashwin": 6,
    "asoj": 6,
    "असोज": 6,
    "kartik": 7,
    "katik": 7,
    "कात्तिक": 7,
    "mangsir": 8,
    "मंसिर": 8,
    "poush": 9,
    "pus": 9,
    "पुष": 9,
    "माघ": 10,
    "magh": 10,
    "falgun": 11,
    "fagun": 11,
    "फागुन": 11,
    "chaitra": 12,
    "चैत": 12,
}
_BS_MONTH_PATTERN = re.compile(
    r"(\d{1,2})\s+(" + "|".join(sorted(_BS_MONTHS, key=len, reverse=True)) + r")\s+(\d{4})",
    re.IGNORECASE,
)


def _replace_bs_months(text: str) -> str:
    """Turn ``15 Shrawan 2081`` into ``15/4/2081`` so numeric parsing can handle it."""

    def substitute(match: re.Match[str]) -> str:
        month = _BS_MONTHS.get(match.group(2).strip().lower())
        if month is None:
            return match.group(0)
        return f"{match.group(1)}/{month}/{match.group(3)}"

    return _BS_MONTH_PATTERN.sub(substitute, text)


_COMMON_FORMATS = (
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%Y.%m.%d",
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%d.%m.%Y",
    "%d %b %Y",
    "%d %B %Y",
    "%b %d, %Y",
    "%B %d, %Y",
    "%b %d %Y",
    "%B %d %Y",
    "%d-%b-%Y",
    "%d %b, %Y",
)


@dataclass(slots=True, frozen=True)
class ParsedDate:
    value: date
    system: DateSystem
    raw: str


def _bs_to_ad(year: int, month: int, day: int) -> date | None:
    try:
        import nepali_datetime
    except ImportError:  # pragma: no cover - dependency is declared
        return None
    try:
        return nepali_datetime.date(year, month, day).to_datetime_date()
    except Exception:
        return None


def _ad_to_bs(value: date) -> str | None:
    try:
        import nepali_datetime
    except ImportError:  # pragma: no cover
        return None
    try:
        bs = nepali_datetime.date.from_datetime_date(value)
        return f"{bs.year:04d}-{bs.month:02d}-{bs.day:02d}"
    except Exception:
        return None


def ad_to_bs_string(value: date | None) -> str | None:
    if value is None:
        return None
    return _ad_to_bs(value)


def _clean_date_text(value: Any) -> str:
    text = normalize_digits(clean_text(value))
    text = _WEEKDAYS.sub(" ", text)
    text = _TRAILING_TZ.sub("", text.strip())
    text = _TIME_SUFFIX.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip(" ,;")
    return text


def _extract_components(text: str) -> tuple[int, int, int] | None:
    """Best-effort numeric date extraction before dateutil fallback."""
    match = re.search(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", text)
    if match:
        return int(match.group(1)), int(match.group(2)), int(match.group(3))
    match = re.search(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})", text)
    if match:
        return None
    return None


def parse_date(
    value: Any,
    *,
    hint: str = "auto",
    day_first: bool = True,
    enable_bs: bool = True,
) -> ParsedDate | None:
    """Parse a date written in AD or BS.

    Returns ``None`` when the value cannot be interpreted safely. The caller is
    expected to mark the row as needing review rather than guessing.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return ParsedDate(value.date(), DateSystem.AD, value.isoformat())
    if isinstance(value, date):
        return ParsedDate(value, DateSystem.AD, value.isoformat())
    if (
        getattr(value, "year", None)
        and getattr(value, "month", None)
        and getattr(value, "day", None)
    ):
        try:
            return ParsedDate(
                date(int(value.year), int(value.month), int(value.day)),
                DateSystem.AD,
                str(value),
            )
        except (TypeError, ValueError):
            return None

    raw = clean_text(value)
    text = _clean_date_text(value)
    if not text:
        return None

    marker_bs = bool(_BS_MARKER.search(raw))
    marker_ad = bool(_AD_MARKER.search(raw))
    text = _BS_MARKER.sub(" ", text)
    text = _AD_MARKER.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip(" ,;")

    bs_month_name = bool(_BS_MONTH_PATTERN.search(text))
    if bs_month_name:
        text = _replace_bs_months(text)

    parsed_dt: datetime | None = None
    for fmt in _COMMON_FORMATS:
        try:
            parsed_dt = datetime.strptime(text, fmt)
            break
        except ValueError:
            continue
    if parsed_dt is None:
        try:
            parsed_dt = dateutil_parser.parse(text, dayfirst=day_first, fuzzy=False)
        except (ValueError, OverflowError, TypeError):
            return None

    year, month, day = parsed_dt.year, parsed_dt.month, parsed_dt.day
    if not 1900 <= year <= 2200:
        return None

    system: DateSystem
    if marker_bs or bs_month_name:
        system = DateSystem.BS
    elif marker_ad:
        system = DateSystem.AD
    elif hint in {"bs", "ad"}:
        system = DateSystem(hint)
    elif 2000 <= year <= 2199 and year > date.today().year + 1:
        system = DateSystem.BS
    else:
        system = DateSystem.AD

    if system is DateSystem.AD:
        return ParsedDate(date(year, month, day), DateSystem.AD, raw)

    if not enable_bs:
        return None
    converted = _bs_to_ad(year, month, day)
    if converted is None:
        return None
    return ParsedDate(converted, DateSystem.BS, raw)
