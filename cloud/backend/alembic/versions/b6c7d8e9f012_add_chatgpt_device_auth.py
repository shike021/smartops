"""add ChatGPT device-code authentication to managed models

Revision ID: b6c7d8e9f012
Revises: a4f8c1d6e9b2
Create Date: 2026-08-27 12:00:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b6c7d8e9f012"
down_revision: Union[str, Sequence[str], None] = "a4f8c1d6e9b2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "ai_models",
        sa.Column("auth_type", sa.String(length=32), nullable=False, server_default="api_key"),
    )


def downgrade() -> None:
    op.drop_column("ai_models", "auth_type")
