"""add execution capability references

Revision ID: 4f2a8c6d1b90
Revises: 0c8d4e6f2a91
Create Date: 2026-08-29 16:10:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "4f2a8c6d1b90"
down_revision: Union[str, Sequence[str], None] = "0c8d4e6f2a91"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("execution_tasks") as batch:
        batch.add_column(sa.Column("capability_id", sa.String(length=128), nullable=True))
    with op.batch_alter_table("approval_requests") as batch:
        batch.add_column(sa.Column("capability_id", sa.String(length=128), nullable=True))
        batch.alter_column(
            "playbook_id",
            existing_type=sa.String(length=128),
            nullable=True,
        )


def downgrade() -> None:
    op.execute(
        "UPDATE approval_requests SET playbook_id = capability_id "
        "WHERE playbook_id IS NULL AND capability_id IS NOT NULL"
    )
    with op.batch_alter_table("approval_requests") as batch:
        batch.alter_column(
            "playbook_id",
            existing_type=sa.String(length=128),
            nullable=False,
        )
        batch.drop_column("capability_id")
    with op.batch_alter_table("execution_tasks") as batch:
        batch.drop_column("capability_id")
