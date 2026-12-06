"""Pure normalizer, date, direction and dedupe primitives."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

import pytest

from app.core.enums import DateSystem, Direction
from app.dedupe.fingerprint import pair_key, suggestion_signature, transaction_fingerprint
from app.dedupe.matchers import (
    UnionFind,
    amounts_equal,
    name_similarity,
    phash_distance,
    phash_similarity,
)
from app.extractors.types import RawRow
from app.normalizers.dates import ad_to_bs_string, parse_date
from app.normalizers.direction import infer_direction
from app.normalizers.items import normalize_item_name
from app.normalizers.money import parse_money, parse_quantity
from app.normalizers.transactions import NormalizationOptions, normalize_row

USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Rs 1,234.50", Decimal("1234.50")),
        ("NPR 1,234", Decimal("1234.00")),
        ("(500)", Decimal("-500.00")),
        ("1.234,56", Decimal("1234.56")),
        ("१२३", Decimal("123.00")),
        ("₹ 99/-", Decimal("99.00")),
        ("-45.5", Decimal("-45.50")),
    ],
)
def test_parse_money(raw: str, expected: Decimal) -> None:
    assert parse_money(raw) == expected


def test_parse_money_rejects_junk() -> None:
    assert parse_money("") is None
    assert parse_money(None) is None
    assert parse_money("not a number") is None
    assert parse_money(True) is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("2", Decimal("2.000")), ("1.5 kg", Decimal("1.500")), ("3,25", Decimal("3.250"))],
)
def test_parse_quantity(raw: str, expected: Decimal) -> None:
    assert parse_quantity(raw) == expected


@pytest.mark.parametrize(
    ("raw", "normalized", "unit"),
    [
        ("1. Coca Cola 500 ML", "coca cola 500ml", "500ml"),
        ("Sugar  1  KG", "sugar 1kg", "1kg"),
        ("Milk", "milk", None),
        ("  *  ", "", None),
    ],
)
def test_normalize_item_name(raw: str, normalized: str, unit: str | None) -> None:
    assert normalize_item_name(raw) == (normalized, unit)


def test_parse_ad_date() -> None:
    parsed = parse_date("2024-07-30")
    assert parsed is not None
    assert parsed.value == date(2024, 7, 30)
    assert parsed.system is DateSystem.AD


def test_parse_nepali_bs_date_with_hint() -> None:
    parsed = parse_date("2081-04-15", hint="bs")
    assert parsed is not None
    assert parsed.value == date(2024, 7, 30)
    assert parsed.system is DateSystem.BS


def test_parse_bs_marker() -> None:
    parsed = parse_date("15 Shrawan 2081 BS")
    assert parsed is not None
    assert parsed.value == date(2024, 7, 30)
    assert parsed.system is DateSystem.BS


def test_ad_to_bs_string() -> None:
    assert ad_to_bs_string(date(2024, 7, 30)) == "2081-04-15"
    assert ad_to_bs_string(None) is None


def test_parse_date_returns_none_for_garbage() -> None:
    assert parse_date(None) is None
    assert parse_date("not a date") is None
    assert parse_date("2081-13-45", hint="bs") is None


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"explicit": "Dr"}, Direction.DEBIT),
        ({"explicit": "credit"}, Direction.CREDIT),
        ({"debit_present": True}, Direction.DEBIT),
        ({"credit_present": True}, Direction.CREDIT),
        ({"debit_present": True, "credit_present": True}, Direction.UNKNOWN),
        ({"hint": "sold"}, Direction.SOLD),
        ({"item_name": "Sales at counter"}, Direction.SOLD),
        ({"item_name": "Purchased stock"}, Direction.BOUGHT),
        ({"item_name": "Milk"}, Direction.BOUGHT),
        ({"item_name": "Capital gain"}, Direction.CREDIT),
        ({"explicit": "profit"}, Direction.CREDIT),
    ],
)
def test_infer_direction(kwargs: dict[str, object], expected: Direction) -> None:
    assert infer_direction(**kwargs) == expected


def test_normalized_item_without_direction_defaults_to_expense() -> None:
    transaction = normalize_row(
        RawRow(line_no=1, values={"item_name": "Milk", "line_total": "25.00"}),
        NormalizationOptions(user_id=USER_ID),
    )

    assert transaction.direction is Direction.BOUGHT


def test_fingerprint_is_stable_and_amount_sensitive() -> None:
    common = {
        "user_id": USER_ID,
        "normalized_name": "coca cola 500ml",
        "txn_date": date(2024, 7, 30),
        "quantity": Decimal("2.000"),
        "direction": Direction.BOUGHT,
        "external_ref": "INV-1",
    }
    first = transaction_fingerprint(line_total=Decimal("100.00"), **common)
    second = transaction_fingerprint(line_total=Decimal("100.00"), **common)
    different = transaction_fingerprint(line_total=Decimal("101.00"), **common)
    assert len(first) == 40
    assert first == second
    assert first != different


def test_pair_and_suggestion_keys_are_order_independent() -> None:
    assert pair_key("transaction", "a", "b") == pair_key("transaction", "b", "a")
    assert suggestion_signature("item", ["a", "b"]) == suggestion_signature("item", ["b", "a"])


def test_union_find_clusters() -> None:
    first, second, third, fourth = (uuid.uuid4() for _ in range(4))
    clusters = UnionFind([first, second, third, fourth])
    clusters.union(first, second)
    clusters.union(second, third)
    assert clusters.clusters() == [sorted([first, second, third])]


def test_similarity_helpers() -> None:
    assert name_similarity("coca cola 500ml", "coca cola 500 ml") > 90
    assert amounts_equal(Decimal("10.00"), Decimal("10.01"), Decimal("0.01"))
    assert not amounts_equal(Decimal("10.00"), Decimal("10.02"), Decimal("0.01"))
    assert phash_distance("0000000000000000", "0000000000000001") == 1
    assert phash_similarity("0000000000000000", "0000000000000001") == 1 - 1 / 64
