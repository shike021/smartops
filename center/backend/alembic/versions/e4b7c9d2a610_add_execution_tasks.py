"""add durable operator execution tasks

Revision ID: e4b7c9d2a610
Revises: b7e3d9a5c406
Create Date: 2026-08-28 21:00:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e4b7c9d2a610"
down_revision: Union[str, Sequence[str], None] = "b7e3d9a5c406"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "execution_tasks",
        sa.Column("execution_task_id", sa.String(length=64), primary_key=True),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("asset_id", sa.String(length=64), nullable=True),
        sa.Column("asset_resolution", sa.String(length=32), nullable=True),
        sa.Column("objective", sa.Text(), nullable=True),
        sa.Column("details", sa.JSON(), nullable=False, server_default=sa.text("'[]'")),
        sa.Column("playbook_id", sa.String(length=128), nullable=True),
        sa.Column("risk_level", sa.String(length=16), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="planning"),
        sa.Column("approval_request_id", sa.String(length=64), nullable=True),
        sa.Column("agent_session_id", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["asset_id"], ["assets.asset_id"]),
        sa.ForeignKeyConstraint(["approval_request_id"], ["approval_requests.approval_request_id"]),
        sa.ForeignKeyConstraint(["agent_session_id"], ["agent_sessions.session_id"]),
        sa.UniqueConstraint("idempotency_key", name="uq_execution_tasks_idempotency_key"),
    )
    op.create_index(
        "ix_execution_tasks_status_created",
        "execution_tasks",
        ["status", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_execution_tasks_status_created", table_name="execution_tasks")
    op.drop_table("execution_tasks")
