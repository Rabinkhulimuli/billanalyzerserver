"""Pagination helpers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from fastapi import Query


@dataclass(slots=True)
class Pagination:
    page: int
    page_size: int

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.page_size

    def meta(self, total: int) -> dict[str, Any]:
        pages = (total + self.page_size - 1) // self.page_size if total else 0
        return {
            "pagination": {
                "page": self.page,
                "page_size": self.page_size,
                "total": total,
                "pages": pages,
                "has_next": self.page < pages,
                "has_prev": self.page > 1,
            }
        }


def pagination_params(
    page: int = Query(1, ge=1, description="1-based page number"),
    page_size: int = Query(50, ge=1, le=200, description="Items per page (max 200)"),
) -> Pagination:
    return Pagination(page=page, page_size=page_size)
