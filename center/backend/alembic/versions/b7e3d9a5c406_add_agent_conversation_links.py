"""add agent conversation links for the interaction agent

Revision ID: b7e3d9a5c406
Revises: d8f1c3a7b502
Create Date: 2026-08-04 12:00:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b7e3d9a5c406"
down_revision: Union[str, Sequence[str], None] = "d8f1c3a7b502"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "agent_conversation_links",
        sa.Column("link_id", sa.String(length=64), nullable=False),
        sa.Column("channel_connection_id", sa.String(length=64), nullable=False),
        sa.Column("external_user_id", sa.String(length=255), nullable=False),
        sa.Column("local_user_id", sa.Integer(), nullable=False),
        sa.Column("agent_session_id", sa.String(length=64), nullable=False),
        sa.Column(
            "last_message_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["agent_session_id"],
            ["agent_sessions.session_id"],
            name="fk_agent_conversation_link_session",
        ),
        sa.ForeignKeyConstraint(
            ["channel_connection_id"],
            ["direct_im_connections.connection_id"],
            name="fk_agent_conversation_link_connection",
        ),
        sa.ForeignKeyConstraint(
            ["local_user_id"],
            ["users.id"],
            name="fk_agent_conversation_link_user",
        ),
        sa.PrimaryKeyConstraint("link_id"),
        sa.UniqueConstraint(
            "channel_connection_id",
            "external_user_id",
            name="uq_agent_conversation_link_channel_user",
        ),
    )


def downgrade() -> None:
    op.drop_table("agent_conversation_links")
