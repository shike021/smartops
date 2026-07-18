"""move OpenAI connections from providers to models

Revision ID: e5b2c9d7f301
Revises: d3e7f9a1c204
Create Date: 2026-07-18 22:10:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e5b2c9d7f301"
down_revision: Union[str, Sequence[str], None] = "d3e7f9a1c204"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("ai_models", sa.Column("provider_name", sa.String(length=255), nullable=True))
    op.add_column("ai_models", sa.Column("endpoint", sa.String(length=1024), nullable=True))
    op.add_column("ai_models", sa.Column("encrypted_api_key", sa.String(length=4096), nullable=True))
    op.add_column("ai_models", sa.Column("adapter_type", sa.String(length=64), nullable=True))
    op.add_column("ai_models", sa.Column("consecutive_retryable_failures", sa.Integer(), nullable=True))
    op.add_column("ai_models", sa.Column("circuit_open_until", sa.DateTime(), nullable=True))
    _copy_provider_values()

    if op.get_bind().dialect.name == "postgresql":
        foreign_keys = sa.inspect(op.get_bind()).get_foreign_keys("ai_models")
        for foreign_key in foreign_keys:
            if foreign_key.get("constrained_columns") == ["provider_id"] and foreign_key.get("name"):
                op.drop_constraint(foreign_key["name"], "ai_models", type_="foreignkey")
        op.drop_constraint("uq_ai_models_provider_upstream", "ai_models", type_="unique")
        op.drop_column("ai_models", "provider_id")
        op.alter_column("ai_models", "provider_name", existing_type=sa.String(length=255), nullable=False)
        op.alter_column("ai_models", "endpoint", existing_type=sa.String(length=1024), nullable=False)
        op.alter_column("ai_models", "encrypted_api_key", existing_type=sa.String(length=4096), nullable=False)
        op.alter_column("ai_models", "adapter_type", existing_type=sa.String(length=64), nullable=False, server_default="openai_compatible")
        op.alter_column("ai_models", "consecutive_retryable_failures", existing_type=sa.Integer(), nullable=False, server_default="0")
        op.create_unique_constraint("uq_ai_models_endpoint_upstream", "ai_models", ["endpoint", "upstream_model_id"])
    else:
        with op.batch_alter_table("ai_models", recreate="always") as batch:
            batch.drop_constraint("uq_ai_models_provider_upstream", type_="unique")
            batch.drop_column("provider_id")
            batch.alter_column("provider_name", existing_type=sa.String(length=255), nullable=False)
            batch.alter_column("endpoint", existing_type=sa.String(length=1024), nullable=False)
            batch.alter_column("encrypted_api_key", existing_type=sa.String(length=4096), nullable=False)
            batch.alter_column("adapter_type", existing_type=sa.String(length=64), nullable=False, server_default="openai_compatible")
            batch.alter_column("consecutive_retryable_failures", existing_type=sa.Integer(), nullable=False, server_default="0")
            batch.create_unique_constraint("uq_ai_models_endpoint_upstream", ["endpoint", "upstream_model_id"])

    op.drop_table("ai_providers")


def _copy_provider_values() -> None:
    bind = op.get_bind()
    providers = sa.table(
        "ai_providers",
        sa.column("provider_id", sa.String),
        sa.column("name", sa.String),
        sa.column("endpoint", sa.String),
        sa.column("encrypted_api_key", sa.String),
        sa.column("adapter_type", sa.String),
        sa.column("consecutive_retryable_failures", sa.Integer),
        sa.column("circuit_open_until", sa.DateTime),
    )
    models = sa.table(
        "ai_models",
        sa.column("model_id", sa.String),
        sa.column("provider_id", sa.String),
        sa.column("provider_name", sa.String),
        sa.column("endpoint", sa.String),
        sa.column("encrypted_api_key", sa.String),
        sa.column("adapter_type", sa.String),
        sa.column("consecutive_retryable_failures", sa.Integer),
        sa.column("circuit_open_until", sa.DateTime),
    )
    rows = bind.execute(
        sa.select(
            models.c.model_id,
            providers.c.name,
            providers.c.endpoint,
            providers.c.encrypted_api_key,
            providers.c.adapter_type,
            providers.c.consecutive_retryable_failures,
            providers.c.circuit_open_until,
        ).select_from(models.join(providers, models.c.provider_id == providers.c.provider_id))
    )
    for row in rows:
        bind.execute(
            models.update()
            .where(models.c.model_id == row.model_id)
            .values(
                provider_name=row.name,
                endpoint=row.endpoint,
                encrypted_api_key=row.encrypted_api_key,
                adapter_type=row.adapter_type or "openai_compatible",
                consecutive_retryable_failures=row.consecutive_retryable_failures or 0,
                circuit_open_until=row.circuit_open_until,
            )
        )


def downgrade() -> None:
    raise RuntimeError("模型连接配置迁移不支持降级；请从升级前数据库备份恢复。")
