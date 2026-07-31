"""add asset memory table

Revision ID: a6c2e7f9d401
Revises: f2b7c3a9d104
Create Date: 2026-07-31 10:00:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a6c2e7f9d401"
down_revision: Union[str, Sequence[str], None] = "f2b7c3a9d104"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "asset_memories",
        sa.Column("memory_id", sa.String(length=64), primary_key=True),
        sa.Column("asset_id", sa.String(length=64), nullable=False),
        sa.Column("category", sa.String(length=32), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False, server_default=sa.text("0.5")),
        sa.Column("source_session_id", sa.String(length=64), nullable=False),
        sa.Column("source_object_type", sa.String(length=64), nullable=False),
        sa.Column("source_object_id", sa.String(length=64), nullable=False),
        sa.Column("verified", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("valid_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("superseded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("superseded_by", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("(datetime('now'))"),
        ),
    )
    op.create_index(
        "ix_asset_memories_asset_category",
        "asset_memories",
        ["asset_id", "category"],
    )
    op.create_index(
        "ix_asset_memories_asset_created",
        "asset_memories",
        ["asset_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_asset_memories_asset_created", table_name="asset_memories")
    op.drop_index("ix_asset_memories_asset_category", table_name="asset_memories")
    op.drop_table("asset_memories")
