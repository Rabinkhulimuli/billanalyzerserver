"""Raw extraction -> canonical transaction rows (pure functions)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from app.core.enums import DateSource, DateSystem, Direction
from app.dedupe.fingerprint import transaction_fingerprint
from app.extractors.types import RawExtraction, RawRow
from app.normalizers.aliases import AliasMap, resolve_alias
from app.normalizers.dates import ParsedDate, parse_date
from app.normalizers.direction import infer_direction
from app.normalizers.items import clean_item_name, normalize_item_name
from app.normalizers.money import (
    detect_currency,
    parse_money,
    parse_quantity,
    quantize_money,
)
from app.utils.text import clean_text


@dataclass(slots=True)
class NormalizationOptions:
    user_id: uuid.UUID
    hint_direction: str | None = None
    default_currency: str = "NPR"
    document_date: date | None = None
    hint_date: date | None = None
    date_system: str = "auto"
    day_first: bool = True
    enable_bs: bool = True
    low_confidence: float = 0.6
    amount_tolerance: Decimal = Decimal("0.05")


@dataclass(slots=True)
class NormalizedTransaction:
    line_no: int
    item_name: str
    normalized_name: str
    item_id: uuid.UUID | None
    quantity: Decimal | None
    unit_price: Decimal | None
    line_total: Decimal | None
    direction: Direction
    txn_date: date | None
    date_source: DateSource
    source_date_text: str | None
    source_date_system: DateSystem | None
    currency: str
    external_ref: str | None
    confidence: float
    needs_review: bool
    fingerprint: str
    reasons: list[str] = field(default_factory=list)


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, round(value, 4)))


def _parse_meta_date(value: object) -> date | None:
    if value is None:
        return None
    if isinstance(value, date):
        return value
    parsed = parse_date(value, hint="ad", day_first=True, enable_bs=False)
    return parsed.value if parsed else None


def _money_from(row: RawRow, key: str) -> Decimal | None:
    return parse_money(row.values.get(key))


def _resolve_date(
    row: RawRow, options: NormalizationOptions
) -> tuple[date | None, DateSource, ParsedDate | None]:
    raw_date = row.values.get("date")
    if raw_date not in (None, ""):
        parsed = parse_date(
            raw_date,
            hint=options.date_system,
            day_first=options.day_first,
            enable_bs=options.enable_bs,
        )
        if parsed is not None:
            return parsed.value, DateSource.EXTRACTED, parsed

    if options.document_date is not None:
        return options.document_date, DateSource.INFERRED, None
    if options.hint_date is not None:
        return options.hint_date, DateSource.INFERRED, None
    return None, DateSource.MISSING, None


def _direction(
    row: RawRow, item_name: str, options: NormalizationOptions
) -> tuple[Direction, bool, bool]:
    debit = _money_from(row, "debit")
    credit = _money_from(row, "credit")
    debit_present = debit is not None and debit != 0
    credit_present = credit is not None and credit != 0
    direction = infer_direction(
        item_name=item_name,
        explicit=row.values.get("direction"),
        debit_present=debit_present,
        credit_present=credit_present,
        hint=options.hint_direction,
    )
    return direction, debit_present, credit_present


def normalize_row(
    row: RawRow,
    options: NormalizationOptions,
    aliases: AliasMap | None = None,
) -> NormalizedTransaction:
    """Normalize a single raw row."""
    item_name = clean_item_name(row.values.get("item_name"))
    normalized_name, _unit_token = normalize_item_name(item_name)
    alias = resolve_alias(normalized_name, aliases)
    item_id: uuid.UUID | None = None
    if alias is not None:
        normalized_name = alias.canonical_normalized
        item_id = alias.item_id

    quantity = parse_quantity(row.values.get("quantity"))
    unit_price = _money_from(row, "unit_price")
    line_total = _money_from(row, "line_total")

    direction, debit_present, credit_present = _direction(row, item_name, options)
    if line_total is None:
        if debit_present:
            line_total = _money_from(row, "debit")
        elif credit_present:
            line_total = _money_from(row, "credit")

    reasons: list[str] = []
    confidence = float(row.confidence or 0.0)

    if quantity is not None and quantity < 0:
        quantity = None
        reasons.append("negative quantity ignored")

    if line_total is None and quantity is not None and unit_price is not None:
        line_total = quantize_money(quantity * unit_price)
        confidence -= 0.05
        reasons.append("line total inferred from quantity × unit price")

    if line_total is not None and unit_price is None and quantity is not None and quantity > 0:
        inferred_price = quantize_money(line_total / quantity)
        if inferred_price is not None:
            unit_price = inferred_price
            confidence -= 0.03
            reasons.append("unit price inferred from line total ÷ quantity")

    if quantity is not None and unit_price is not None and line_total is not None:
        expected = quantize_money(quantity * unit_price)
        if expected is not None and abs(expected - line_total) > options.amount_tolerance:
            reasons.append(
                f"quantity × unit price ({expected}) does not match line total ({line_total})"
            )
            confidence -= 0.2

    txn_date, date_source, parsed_date = _resolve_date(row, options)
    if date_source is DateSource.INFERRED:
        confidence -= 0.05
        reasons.append("date inferred from document/upload default")
    elif date_source is DateSource.MISSING:
        confidence -= 0.2
        reasons.append("date missing")

    if direction is Direction.UNKNOWN:
        confidence -= 0.25
        reasons.append("direction could not be determined")
    if not item_name:
        confidence -= 0.15
        reasons.append("item name missing")
    if line_total is None:
        confidence -= 0.2
        reasons.append("amount missing")

    currency_value = clean_text(row.values.get("currency")).upper()
    if len(currency_value) == 3 and currency_value.isalpha():
        currency = currency_value
    else:
        context_text = " ".join(
            clean_text(value) for value in row.values.values() if value is not None
        )
        currency = detect_currency(context_text, options.default_currency.upper())

    external_ref = clean_text(row.values.get("external_ref")) or None
    confidence = _clamp(confidence)
    needs_review = (
        confidence < options.low_confidence
        or direction is Direction.UNKNOWN
        or date_source is DateSource.MISSING
        or not item_name
        or line_total is None
        or any("does not match" in reason for reason in reasons)
    )

    fingerprint = transaction_fingerprint(
        user_id=options.user_id,
        normalized_name=normalized_name,
        txn_date=txn_date,
        line_total=line_total,
        quantity=quantity,
        direction=direction,
        external_ref=external_ref,
    )

    return NormalizedTransaction(
        line_no=row.line_no,
        item_name=item_name,
        normalized_name=normalized_name,
        item_id=item_id,
        quantity=quantity,
        unit_price=unit_price,
        line_total=line_total,
        direction=direction,
        txn_date=txn_date,
        date_source=date_source,
        source_date_text=clean_text(row.values.get("date")) or None,
        source_date_system=parsed_date.system if parsed_date else None,
        currency=currency,
        external_ref=external_ref,
        confidence=confidence,
        needs_review=needs_review,
        fingerprint=fingerprint,
        reasons=reasons,
    )


def normalize_extraction(
    raw: RawExtraction,
    options: NormalizationOptions,
    aliases: AliasMap | None = None,
) -> list[NormalizedTransaction]:
    """Normalize every row of an extraction."""
    if options.document_date is None:
        metadata_date = raw.metadata.get("document_date")
        if metadata_date not in (None, ""):
            parsed_meta = parse_date(
                metadata_date,
                hint=options.date_system,
                day_first=options.day_first,
                enable_bs=options.enable_bs,
            )
            if parsed_meta is not None:
                options.document_date = parsed_meta.value
    return [normalize_row(row, options, aliases) for row in raw.rows]
