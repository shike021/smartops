"""add action_snapshot and asset_action_leases for execution verification agent

Revision ID: c3e7a5d8f9b1
Revises: b2f6d9c4e1a0
Create Date: 2026-07-31 10:00:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c3e7a5d8f9b1"
down_revision: Union[str, Sequence[str], None] = "b2f6d9c4e1a0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 审批时冻结的执行快照 —— 执行 Agent 重验时对比
    op.add_column(
        "approval_requests",
        sa.Column("action_snapshot", sa.JSON, nullable=True),
    )
    # 资产写租约表 —— 保证同一资产串行写入
    op.create_table(
        "asset_action_leases",
        sa.Column("asset_id", sa.String(128), primary_key=True),
        sa.Column("action_run_id", sa.String(64), nullable=False),
        sa.Column("lease_token", sa.String(64), nullable=False),
        sa.Column("fence_token", sa.Integer, nullable=False, server_default="0"),
        sa.Column("state", sa.String(32), nullable=False, server_default="active"),
        sa.Column("expires_at", sa.DateTime, nullable=False),
        sa.Column("heartbeat_at", sa.DateTime, nullable=False),
        sa.Column("created_at", sa.DateTime, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime, server_default=sa.func.now()),
    )


def downgrade() -> None:
    op.drop_table("asset_action_leases")
    op.drop_column("approval_requests", "action_snapshot")
