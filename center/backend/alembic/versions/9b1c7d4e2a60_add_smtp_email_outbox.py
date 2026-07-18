"""add smtp configuration and email outbox

Revision ID: 9b1c7d4e2a60
Revises: f24a8c1d9e70
"""
from alembic import op
import sqlalchemy as sa

revision = "9b1c7d4e2a60"
down_revision = "f24a8c1d9e70"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table("smtp_configurations", sa.Column("config_id", sa.Integer(), primary_key=True), sa.Column("host", sa.String(255), nullable=False), sa.Column("port", sa.Integer(), nullable=False), sa.Column("tls_mode", sa.String(16), nullable=False), sa.Column("username", sa.String(255)), sa.Column("encrypted_password", sa.Text()), sa.Column("sender", sa.String(320), nullable=False), sa.Column("reply_to", sa.String(320)), sa.Column("enabled", sa.Boolean(), nullable=False), sa.Column("updated_at", sa.DateTime(), nullable=False))
    op.create_table("email_outbox_deliveries", sa.Column("delivery_id", sa.String(64), primary_key=True), sa.Column("event_type", sa.String(64), nullable=False), sa.Column("recipients", sa.JSON(), nullable=False), sa.Column("subject", sa.String(255), nullable=False), sa.Column("body_text", sa.Text(), nullable=False), sa.Column("body_html", sa.Text()), sa.Column("idempotency_key", sa.String(255), nullable=False, unique=True), sa.Column("status", sa.String(32), nullable=False), sa.Column("attempts", sa.Integer(), nullable=False), sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False), sa.Column("last_error_type", sa.String(128)), sa.Column("created_at", sa.DateTime(timezone=True), nullable=False), sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False), sa.Column("delivered_at", sa.DateTime(timezone=True)))
    op.create_table("notification_policy_configurations", sa.Column("config_id", sa.Integer(), primary_key=True), sa.Column("recipient_groups", sa.JSON(), nullable=False), sa.Column("event_groups", sa.JSON(), nullable=False), sa.Column("enabled_events", sa.JSON(), nullable=False), sa.Column("updated_at", sa.DateTime(), nullable=False))
    op.create_index("ix_email_outbox_due", "email_outbox_deliveries", ["status", "next_attempt_at"])


def downgrade() -> None:
    op.drop_index("ix_email_outbox_due", table_name="email_outbox_deliveries")
    op.drop_table("notification_policy_configurations")
    op.drop_table("email_outbox_deliveries")
    op.drop_table("smtp_configurations")
