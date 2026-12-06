"""Stable fingerprints and dismissal/suggestion keys."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import date
from decimal import Decimal

from app.normalizers.money import money_text, quantity_text
from app.utils.hashing import sha1_of


def transaction_fingerprint(
    *,
    user_id: uuid.UUID,
    normalized_name: str,
    txn_date: date | None,
    line_total: Decimal | None,
    quantity: Decimal | None,
    direction: object,
    external_ref: str | None,
) -> str:
    """SHA-1 fingerprint of the fields that define a duplicate purchase."""
    return sha1_of(
        "txn-v1",
        user_id,
        normalized_name.strip().lower(),
        txn_date.isoformat() if txn_date else None,
        money_text(line_total),
        quantity_text(quantity),
        str(direction),
        external_ref.strip().lower() if external_ref else None,
    )


def pair_key(kind: str, first: object, second: object) -> str:
    """Order-independent key for a dismissed pair."""
    a, b = sorted((str(first), str(second)))
    return sha1_of("pair-v1", kind, a, b)


def suggestion_signature(kind: str, member_ids: Sequence[object]) -> str:
    ordered = sorted(str(member) for member in set(member_ids))
    return sha1_of("suggestion-v1", kind, *ordered)


def document_ref(document_id: uuid.UUID | str) -> str:
    return f"doc:{document_id}"


def transaction_ref(transaction_id: uuid.UUID | str) -> str:
    return f"txn:{transaction_id}"


def upload_ref(batch_item_id: uuid.UUID | str) -> str:
    return f"upload:{batch_item_id}"


def parse_ref(ref: str) -> tuple[str, str]:
    prefix, _, value = ref.partition(":")
    return prefix, value
