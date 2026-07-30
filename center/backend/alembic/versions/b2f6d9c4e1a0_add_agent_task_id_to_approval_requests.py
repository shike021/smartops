"""add agent task reference to approval requests

Revision ID: b2f6d9c4e1a0
Revises: a1e5f8c3d2b0
Create Date: 2026-07-30 16:00:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b2f6d9c4e1a0"
down_revision: Union[str, Sequence[str], None] = "a1e5f8c3d2b0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "approval_requests",
        sa.Column("agent_task_id", sa.String(64), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("approval_requests", "agent_task_id")
