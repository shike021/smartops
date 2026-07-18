"""add AI model catalog

Revision ID: f7a91c2b4d6e
Revises: ceb23b0084cb
Create Date: 2026-07-18 13:20:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f7a91c2b4d6e"
down_revision: Union[str, Sequence[str], None] = "ceb23b0084cb"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "ai_providers",
        sa.Column("provider_id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("endpoint", sa.String(length=1024), nullable=False),
        sa.Column("encrypted_api_key", sa.String(length=4096), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("last_tested_at", sa.DateTime(), nullable=True),
        sa.Column("last_test_status", sa.String(length=32), nullable=False),
        sa.Column("last_test_latency_ms", sa.Integer(), nullable=True),
        sa.Column("last_test_error_category", sa.String(length=64), nullable=True),
        sa.PrimaryKeyConstraint("provider_id"),
        sa.UniqueConstraint("name"),
    )
    op.create_table(
        "ai_models",
        sa.Column("model_id", sa.String(length=64), nullable=False),
        sa.Column("provider_id", sa.String(length=64), nullable=False),
        sa.Column("upstream_model_id", sa.String(length=255), nullable=False),
        sa.Column("display_name", sa.String(length=255), nullable=False),
        sa.Column("capabilities", sa.JSON(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("is_global_default", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("last_tested_at", sa.DateTime(), nullable=True),
        sa.Column("last_test_status", sa.String(length=32), nullable=False),
        sa.Column("last_test_latency_ms", sa.Integer(), nullable=True),
        sa.Column("last_test_error_category", sa.String(length=64), nullable=True),
        sa.ForeignKeyConstraint(["provider_id"], ["ai_providers.provider_id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("model_id"),
        sa.UniqueConstraint("provider_id", "upstream_model_id", name="uq_ai_models_provider_upstream"),
    )
    op.create_index(
        "uq_ai_models_one_global_default",
        "ai_models",
        ["is_global_default"],
        unique=True,
        sqlite_where=sa.text("is_global_default = 1"),
        postgresql_where=sa.text("is_global_default"),
    )
    op.create_table(
        "license_ai_models",
        sa.Column("license_id", sa.String(length=64), nullable=False),
        sa.Column("model_id", sa.String(length=64), nullable=False),
        sa.Column("is_default", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["license_id"], ["licenses.license_id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["model_id"], ["ai_models.model_id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("license_id", "model_id"),
    )
    op.create_index(
        "uq_license_ai_models_one_default",
        "license_ai_models",
        ["license_id"],
        unique=True,
        sqlite_where=sa.text("is_default = 1"),
        postgresql_where=sa.text("is_default"),
    )


def downgrade() -> None:
    op.drop_index("uq_license_ai_models_one_default", table_name="license_ai_models")
    op.drop_table("license_ai_models")
    op.drop_index("uq_ai_models_one_global_default", table_name="ai_models")
    op.drop_table("ai_models")
    op.drop_table("ai_providers")
