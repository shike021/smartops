"""add durable asset login discovery

Revision ID: f9c2e7b4a105
Revises: 4f2a8c6d1b90
Create Date: 2026-08-31 11:30:00.000000
"""
from __future__ import annotations

from datetime import datetime
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f9c2e7b4a105"
down_revision: Union[str, Sequence[str], None] = "4f2a8c6d1b90"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "asset_discovery_jobs",
        sa.Column("job_id", sa.String(length=64), nullable=False),
        sa.Column("batch_id", sa.String(length=64), nullable=False),
        sa.Column("asset_id", sa.String(length=64), nullable=False),
        sa.Column("credential_id", sa.String(length=64), nullable=False),
        sa.Column("binding_id", sa.String(length=64), nullable=False),
        sa.Column("requested_port", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="queued"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default=sa.text("2")),
        sa.Column("last_enqueued_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_token", sa.String(length=64), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("detected_protocol", sa.String(length=32), nullable=True),
        sa.Column("detected_port", sa.Integer(), nullable=True),
        sa.Column("detected_os_family", sa.String(length=64), nullable=True),
        sa.Column("detected_os_name", sa.String(length=128), nullable=True),
        sa.Column("detected_os_version", sa.String(length=128), nullable=True),
        sa.Column("failure_category", sa.String(length=64), nullable=True),
        sa.Column("attempt_summary", sa.JSON(), nullable=False, server_default=sa.text("'[]'")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["asset_id"], ["assets.asset_id"]),
        sa.ForeignKeyConstraint(["credential_id"], ["credentials.credential_id"]),
        sa.PrimaryKeyConstraint("job_id"),
    )
    op.create_index(
        "ix_asset_discovery_jobs_status_enqueued",
        "asset_discovery_jobs",
        ["status", "last_enqueued_at"],
    )
    op.create_index(
        "ix_asset_discovery_jobs_batch",
        "asset_discovery_jobs",
        ["batch_id", "created_at"],
    )
    op.create_table(
        "asset_endpoints",
        sa.Column("endpoint_id", sa.String(length=64), nullable=False),
        sa.Column("asset_id", sa.String(length=64), nullable=False),
        sa.Column("protocol", sa.String(length=32), nullable=False),
        sa.Column("port", sa.Integer(), nullable=False),
        sa.Column("tls", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="verified"),
        sa.Column("details", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("detected_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["asset_id"], ["assets.asset_id"]),
        sa.PrimaryKeyConstraint("endpoint_id"),
        sa.UniqueConstraint("asset_id", "protocol", "port", name="uq_asset_endpoint_protocol_port"),
    )

    bind = op.get_bind()
    if bind.execute(sa.text("SELECT 1 FROM asset_platforms WHERE platform_id = 'routeros'")).first() is None:
        platforms = sa.table(
            "asset_platforms",
            sa.column("platform_id", sa.String),
            sa.column("name", sa.String),
            sa.column("category", sa.String),
            sa.column("protocols", sa.JSON),
            sa.column("default_port", sa.Integer),
            sa.column("field_schema", sa.JSON),
            sa.column("capability_level", sa.String),
            sa.column("builtin", sa.Boolean),
            sa.column("enabled", sa.Boolean),
            sa.column("created_at", sa.DateTime),
            sa.column("updated_at", sa.DateTime),
        )
        now = datetime.utcnow()
        bind.execute(
            sa.insert(platforms),
            {
                "platform_id": "routeros",
                "name": "RouterOS",
                "category": "network",
                "protocols": ["SSH", "ROUTEROS_API_TLS"],
                "default_port": 22,
                "field_schema": {},
                "capability_level": "execution",
                "builtin": True,
                "enabled": True,
                "created_at": now,
                "updated_at": now,
            },
        )


def downgrade() -> None:
    op.drop_table("asset_endpoints")
    op.drop_index("ix_asset_discovery_jobs_batch", table_name="asset_discovery_jobs")
    op.drop_index("ix_asset_discovery_jobs_status_enqueued", table_name="asset_discovery_jobs")
    op.drop_table("asset_discovery_jobs")
    op.execute(
        sa.text(
            "DELETE FROM asset_platforms WHERE platform_id = 'routeros' "
            "AND NOT EXISTS (SELECT 1 FROM assets WHERE platform_id = 'routeros')"
        )
    )
