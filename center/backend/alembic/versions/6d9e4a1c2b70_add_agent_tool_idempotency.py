"""add agent tool idempotency

Revision ID: 6d9e4a1c2b70
Revises: f2b7c3a9d104
Create Date: 2026-07-29 02:00:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "6d9e4a1c2b70"
down_revision: Union[str, Sequence[str], None] = "f2b7c3a9d104"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("agent_tool_calls", sa.Column("idempotency_key", sa.String(length=255), nullable=True))
    op.create_index(
        "uq_agent_tool_calls_idempotency_key",
        "agent_tool_calls",
        ["idempotency_key"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("uq_agent_tool_calls_idempotency_key", table_name="agent_tool_calls")
    op.drop_column("agent_tool_calls", "idempotency_key")
