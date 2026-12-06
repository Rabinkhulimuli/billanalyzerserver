"""Pure similarity matchers used by the dedupe engine and suggestion builder."""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from decimal import Decimal

from rapidfuzz import fuzz


def name_similarity(first: str, second: str) -> float:
    """0-100 token-set similarity, stable for item names."""
    if not first or not second:
        return 0.0
    return float(fuzz.token_set_ratio(first, second))


def amounts_equal(first: Decimal | None, second: Decimal | None, tolerance: Decimal) -> bool:
    if first is None or second is None:
        return False
    return abs(first - second) <= tolerance


def phash_distance(first: str | None, second: str | None) -> int:
    """Hamming distance between two 16-char hex perceptual hashes."""
    if not first or not second:
        return 64
    try:
        return (int(first, 16) ^ int(second, 16)).bit_count()
    except ValueError:
        return 64


def phash_similarity(first: str | None, second: str | None) -> float:
    return 1.0 - (phash_distance(first, second) / 64.0)


class UnionFind:
    """Small union-find for clustering ids."""

    def __init__(self, ids: Iterable[uuid.UUID]) -> None:
        self._parent: dict[uuid.UUID, uuid.UUID] = {item: item for item in ids}

    def find(self, item: uuid.UUID) -> uuid.UUID:
        parent = self._parent[item]
        while parent != self._parent[parent]:
            self._parent[parent] = self._parent[self._parent[parent]]
            parent = self._parent[parent]
        self._parent[item] = parent
        return parent

    def union(self, first: uuid.UUID, second: uuid.UUID) -> None:
        root_first = self.find(first)
        root_second = self.find(second)
        if root_first != root_second:
            self._parent[root_second] = root_first

    def clusters(self) -> list[list[uuid.UUID]]:
        groups: dict[uuid.UUID, list[uuid.UUID]] = {}
        for item in self._parent:
            groups.setdefault(self.find(item), []).append(item)
        return [sorted(members) for members in groups.values() if len(members) > 1]
