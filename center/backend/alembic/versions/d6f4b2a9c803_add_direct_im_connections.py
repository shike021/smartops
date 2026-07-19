"""add direct QQ and WeChat IM connections

Revision ID: d6f4b2a9c803
Revises: a4c2e6f8b901
Create Date: 2026-07-19 17:00:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d6f4b2a9c803"
down_revision: Union[str, Sequence[str], None] = "a4c2e6f8b901"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("approval_requests") as batch:
        batch.add_column(sa.Column("requested_by_user_id", sa.Integer(), nullable=True))
        batch.create_foreign_key(
            "fk_approval_requests_requested_by_user",
            "users",
            ["requested_by_user_id"],
            ["id"],
        )
    op.create_table(
        "direct_im_connections",
        sa.Column("connection_id", sa.String(length=64), primary_key=True),
        sa.Column("platform", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("config_encrypted", sa.Text(), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("last_error", sa.String(length=512), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "direct_im_user_bindings",
        sa.Column("binding_id", sa.String(length=64), primary_key=True),
        sa.Column("connection_id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("external_user_id", sa.String(length=255), nullable=True),
        sa.Column("external_display_name", sa.String(length=255), nullable=True),
        sa.Column("last_context_token_encrypted", sa.Text(), nullable=True),
        sa.Column("bind_code_hash", sa.String(length=64), nullable=False),
        sa.Column("code_expires_at", sa.DateTime(), nullable=False),
        sa.Column("activated_at", sa.DateTime(), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["connection_id"], ["direct_im_connections.connection_id"]),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.UniqueConstraint("connection_id", "user_id", name="uq_direct_im_binding_connection_user"),
        sa.UniqueConstraint("connection_id", "external_user_id", name="uq_direct_im_binding_connection_external_user"),
    )
    op.create_table(
        "direct_im_message_receipts",
        sa.Column("receipt_id", sa.String(length=64), primary_key=True),
        sa.Column("connection_id", sa.String(length=64), nullable=False),
        sa.Column("event_id", sa.String(length=255), nullable=False),
        sa.Column("sender_id", sa.String(length=255), nullable=False),
        sa.Column("response_payload", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["connection_id"], ["direct_im_connections.connection_id"]),
        sa.UniqueConstraint("connection_id", "event_id", name="uq_direct_im_message_receipt_event"),
    )
    op.create_table(
        "direct_im_outbound_deliveries",
        sa.Column("delivery_id", sa.String(length=64), primary_key=True),
        sa.Column("connection_id", sa.String(length=64), nullable=False),
        sa.Column("binding_id", sa.String(length=64), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=255), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.String(length=512), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("delivered_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["connection_id"], ["direct_im_connections.connection_id"]),
        sa.ForeignKeyConstraint(["binding_id"], ["direct_im_user_bindings.binding_id"]),
        sa.UniqueConstraint("idempotency_key", name="uq_direct_im_outbound_delivery_idempotency"),
    )


def downgrade() -> None:
    op.drop_table("direct_im_outbound_deliveries")
    op.drop_table("direct_im_message_receipts")
    op.drop_table("direct_im_user_bindings")
    op.drop_table("direct_im_connections")
    with op.batch_alter_table("approval_requests") as batch:
        batch.drop_constraint("fk_approval_requests_requested_by_user", type_="foreignkey")
        batch.drop_column("requested_by_user_id")
