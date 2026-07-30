"""add incident evidence revision

Revision ID: a1e5f8c3d2b0
Revises: 8c3f7a2d1e60
Create Date: 2026-07-30 12:00:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a1e5f8c3d2b0"
down_revision: Union[str, Sequence[str], None] = "8c3f7a2d1e60"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "incidents",
        sa.Column("evidence_revision", sa.Integer(), nullable=False, server_default="1"),
    )


def downgrade() -> None:
    op.drop_column("incidents", "evidence_revision")
