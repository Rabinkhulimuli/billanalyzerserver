"""Add Cloudinary source storage metadata to documents.

Revision ID: a41c7e29b604
Revises: 1949f0eadc07
Create Date: 2026-12-06
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a41c7e29b604"
down_revision: str | None = "1949f0eadc07"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "documents",
        "stored_path",
        existing_type=sa.Text(),
        nullable=True,
    )
    op.add_column(
        "documents",
        sa.Column(
            "storage_provider",
            sa.String(length=16),
            server_default=sa.text("'local'"),
            nullable=False,
        ),
    )
    op.add_column("documents", sa.Column("cloudinary_public_id", sa.Text(), nullable=True))
    op.add_column(
        "documents",
        sa.Column("cloudinary_resource_type", sa.String(length=16), nullable=True),
    )
    op.add_column(
        "documents",
        sa.Column("cloudinary_format", sa.String(length=32), nullable=True),
    )
    op.create_check_constraint(
        op.f("ck_documents_storage_provider"),
        "documents",
        "storage_provider IN ('local','cloudinary')",
    )


def downgrade() -> None:
    connection = op.get_bind()
    has_cloudinary_documents = connection.execute(
        sa.text("SELECT EXISTS (SELECT 1 FROM documents WHERE storage_provider = 'cloudinary')")
    ).scalar()
    if has_cloudinary_documents:
        raise RuntimeError("Cannot downgrade while Cloudinary-backed documents exist.")

    op.drop_constraint(op.f("ck_documents_storage_provider"), "documents", type_="check")
    op.drop_column("documents", "cloudinary_format")
    op.drop_column("documents", "cloudinary_resource_type")
    op.drop_column("documents", "cloudinary_public_id")
    op.drop_column("documents", "storage_provider")
    op.alter_column(
        "documents",
        "stored_path",
        existing_type=sa.Text(),
        nullable=False,
    )
