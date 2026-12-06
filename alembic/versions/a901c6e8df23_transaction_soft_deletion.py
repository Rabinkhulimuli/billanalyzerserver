"""Add recoverable soft deletion for transaction rows.

Revision ID: a901c6e8df23
Revises: a41c7e29b604
Create Date: 2026-12-06
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a901c6e8df23"
down_revision: str | None = "a41c7e29b604"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "transactions",
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_transactions_current_user_document",
        "transactions",
        ["user_id", "document_id"],
        postgresql_where=sa.text("is_current AND deleted_at IS NULL"),
    )


def downgrade() -> None:
    connection = op.get_bind()
    has_deleted_transactions = connection.execute(
        sa.text("SELECT EXISTS (SELECT 1 FROM transactions WHERE deleted_at IS NOT NULL)")
    ).scalar()
    if has_deleted_transactions:
        raise RuntimeError("Cannot downgrade while soft-deleted transactions exist.")

    op.drop_index("ix_transactions_current_user_document", table_name="transactions")
    op.drop_column("transactions", "deleted_at")
