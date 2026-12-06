"""Alias resolution contract used by the pure normalizer."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(slots=True, frozen=True)
class AliasTarget:
    canonical_normalized: str
    item_id: uuid.UUID | None


AliasMap = Mapping[str, AliasTarget]


def resolve_alias(normalized_name: str, aliases: AliasMap | None) -> AliasTarget | None:
    if not aliases:
        return None
    return aliases.get(normalized_name)
