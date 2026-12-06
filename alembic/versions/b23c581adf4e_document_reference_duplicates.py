"""Track pending document duplicates by voucher/reference.

Revision ID: b23c581adf4e
Revises: a901c6e8df23
Create Date: 2026-12-06
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b23c581adf4e"
down_revision: str | None = "a901c6e8df23"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "documents",
        sa.Column("duplicate_of_document_id", sa.Uuid(), nullable=True),
    )
    op.create_foreign_key(
        "fk_documents_duplicate_of_document_id_documents",
        "documents",
        "documents",
        ["duplicate_of_document_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_check_constraint(
        op.f("ck_documents_duplicate_not_self"),
        "documents",
        "duplicate_of_document_id IS NULL OR duplicate_of_document_id <> id",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_documents_duplicate_not_self"), "documents", type_="check")
    op.drop_constraint(
        "fk_documents_duplicate_of_document_id_documents",
        "documents",
        type_="foreignkey",
    )
    op.drop_column("documents", "duplicate_of_document_id")
