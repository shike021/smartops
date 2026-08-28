"""allow managed model configuration variants

Revision ID: d9e0f1a2b3c4
Revises: c8d9e0f1a2b3
Create Date: 2026-08-28 12:00:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d9e0f1a2b3c4"
down_revision: Union[str, Sequence[str], None] = "c8d9e0f1a2b3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _dialect() -> str:
    return op.get_bind().dialect.name


def upgrade() -> None:
    if _dialect() == "sqlite":
        with op.batch_alter_table("ai_models") as batch_op:
            batch_op.drop_constraint("uq_ai_models_endpoint_upstream", type_="unique")
    else:
        op.drop_constraint("uq_ai_models_endpoint_upstream", "ai_models", type_="unique")

    op.create_index(
        "uq_ai_models_endpoint_upstream_options",
        "ai_models",
        [
            "endpoint",
            "upstream_model_id",
            sa.text("coalesce(reasoning_effort, '')"),
            sa.text("coalesce(service_tier, '')"),
        ],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("uq_ai_models_endpoint_upstream_options", table_name="ai_models")
    if _dialect() == "sqlite":
        with op.batch_alter_table("ai_models") as batch_op:
            batch_op.create_unique_constraint(
                "uq_ai_models_endpoint_upstream",
                ["endpoint", "upstream_model_id"],
            )
    else:
        op.create_unique_constraint(
            "uq_ai_models_endpoint_upstream",
            "ai_models",
            ["endpoint", "upstream_model_id"],
        )
