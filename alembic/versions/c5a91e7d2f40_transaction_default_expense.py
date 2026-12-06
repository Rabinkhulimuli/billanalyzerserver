"""Default transaction direction to purchased/expense.

Revision ID: c5a91e7d2f40
Revises: b23c581adf4e
Create Date: 2026-12-06
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c5a91e7d2f40"
down_revision: str | None = "b23c581adf4e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "transactions",
        "direction",
        existing_type=sa.String(length=16),
        existing_nullable=False,
        server_default=sa.text("'bought'"),
    )


def downgrade() -> None:
    op.alter_column(
        "transactions",
        "direction",
        existing_type=sa.String(length=16),
        existing_nullable=False,
        server_default=sa.text("'unknown'"),
    )
