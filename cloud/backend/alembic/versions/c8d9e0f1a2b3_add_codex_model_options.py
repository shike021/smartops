"""add Codex model reasoning and service tier options

Revision ID: c8d9e0f1a2b3
Revises: b6c7d8e9f012
Create Date: 2026-08-27 20:05:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c8d9e0f1a2b3"
down_revision: Union[str, Sequence[str], None] = "b6c7d8e9f012"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("ai_models", sa.Column("reasoning_effort", sa.String(length=32), nullable=True))
    op.add_column("ai_models", sa.Column("service_tier", sa.String(length=64), nullable=True))


def downgrade() -> None:
    op.drop_column("ai_models", "service_tier")
    op.drop_column("ai_models", "reasoning_effort")
