"""add OpenAI compatible model gateway

Revision ID: d3e7f9a1c204
Revises: f7a91c2b4d6e
Create Date: 2026-07-18 18:10:00.000000
"""
from __future__ import annotations

from datetime import datetime
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d3e7f9a1c204"
down_revision: Union[str, Sequence[str], None] = "f7a91c2b4d6e"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "ai_providers",
        sa.Column("adapter_type", sa.String(length=64), nullable=False, server_default="openai_compatible"),
    )
    op.add_column(
        "ai_providers",
        sa.Column("consecutive_retryable_failures", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column("ai_providers", sa.Column("circuit_open_until", sa.DateTime(), nullable=True))
    op.create_table(
        "ai_model_routes",
        sa.Column("route_id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("workload", sa.String(length=64), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("route_id"),
        sa.UniqueConstraint("name"),
    )
    op.create_table(
        "ai_model_route_targets",
        sa.Column("route_id", sa.String(length=64), nullable=False),
        sa.Column("model_id", sa.String(length=64), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["route_id"], ["ai_model_routes.route_id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["model_id"], ["ai_models.model_id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("route_id", "model_id"),
        sa.UniqueConstraint("route_id", "priority", name="uq_ai_model_route_targets_priority"),
    )
    op.create_table(
        "license_ai_model_routes",
        sa.Column("license_id", sa.String(length=64), nullable=False),
        sa.Column("route_id", sa.String(length=64), nullable=False),
        sa.Column("is_default", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["license_id"], ["licenses.license_id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["route_id"], ["ai_model_routes.route_id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("license_id", "route_id"),
    )
    op.create_index(
        "uq_license_ai_model_routes_one_default",
        "license_ai_model_routes",
        ["license_id"],
        unique=True,
        sqlite_where=sa.text("is_default = 1"),
        postgresql_where=sa.text("is_default"),
    )
    op.create_table(
        "ai_usage_records",
        sa.Column("request_id", sa.String(length=64), nullable=False),
        sa.Column("license_id", sa.String(length=64), nullable=False),
        sa.Column("installation_id", sa.String(length=64), nullable=False),
        sa.Column("route_id", sa.String(length=64), nullable=True),
        sa.Column("provider_id", sa.String(length=64), nullable=True),
        sa.Column("model_id", sa.String(length=64), nullable=True),
        sa.Column("result", sa.String(length=32), nullable=False),
        sa.Column("status_category", sa.String(length=64), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("prompt_tokens", sa.Integer(), nullable=True),
        sa.Column("completion_tokens", sa.Integer(), nullable=True),
        sa.Column("total_tokens", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("request_id"),
    )
    op.create_index("ix_ai_usage_records_license_created", "ai_usage_records", ["license_id", "created_at"])
    _migrate_legacy_default_models()


def _migrate_legacy_default_models() -> None:
    bind = op.get_bind()
    legacy = sa.table(
        "license_ai_models",
        sa.column("license_id", sa.String),
        sa.column("model_id", sa.String),
        sa.column("is_default", sa.Boolean),
    )
    routes = sa.table(
        "ai_model_routes",
        sa.column("route_id", sa.String),
        sa.column("name", sa.String),
        sa.column("workload", sa.String),
        sa.column("enabled", sa.Boolean),
        sa.column("created_at", sa.DateTime),
        sa.column("updated_at", sa.DateTime),
    )
    targets = sa.table(
        "ai_model_route_targets",
        sa.column("route_id", sa.String),
        sa.column("model_id", sa.String),
        sa.column("priority", sa.Integer),
        sa.column("created_at", sa.DateTime),
    )
    assignments = sa.table(
        "license_ai_model_routes",
        sa.column("license_id", sa.String),
        sa.column("route_id", sa.String),
        sa.column("is_default", sa.Boolean),
        sa.column("created_at", sa.DateTime),
    )
    now = datetime.utcnow()
    seen_models: set[str] = set()
    for license_id, model_id in bind.execute(sa.select(legacy.c.license_id, legacy.c.model_id).where(legacy.c.is_default.is_(True))):
        route_id = f"route_legacy_{str(model_id)[-40:]}"
        if model_id not in seen_models:
            bind.execute(
                routes.insert().values(
                    route_id=route_id,
                    name=f"迁移分析路由 {str(model_id)[-8:]}",
                    workload="incident_analysis",
                    enabled=True,
                    created_at=now,
                    updated_at=now,
                )
            )
            bind.execute(targets.insert().values(route_id=route_id, model_id=model_id, priority=1, created_at=now))
            seen_models.add(model_id)
        bind.execute(assignments.insert().values(license_id=license_id, route_id=route_id, is_default=True, created_at=now))


def downgrade() -> None:
    op.drop_index("ix_ai_usage_records_license_created", table_name="ai_usage_records")
    op.drop_table("ai_usage_records")
    op.drop_index("uq_license_ai_model_routes_one_default", table_name="license_ai_model_routes")
    op.drop_table("license_ai_model_routes")
    op.drop_table("ai_model_route_targets")
    op.drop_table("ai_model_routes")
    op.drop_column("ai_providers", "circuit_open_until")
    op.drop_column("ai_providers", "consecutive_retryable_failures")
    op.drop_column("ai_providers", "adapter_type")
