"""add workload routing columns and constraints

Revision ID: a4f8c1d6e9b2
Revises: e5b2c9d7f301
Create Date: 2026-07-31 10:00:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a4f8c1d6e9b2"
down_revision: Union[str, Sequence[str], None] = "e5b2c9d7f301"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _dialect() -> str:
    return op.get_bind().dialect.name


def upgrade() -> None:
    # ai_models: add structured_output_mode (safe on SQLite)
    op.add_column("ai_models", sa.Column("structured_output_mode", sa.String(32), nullable=False, server_default="json_object"))

    # ai_usage_records: add columns
    op.add_column("ai_usage_records", sa.Column("workload", sa.String(64), nullable=False, server_default="incident_diagnosis"))
    op.add_column("ai_usage_records", sa.Column("context_hash", sa.String(64), nullable=True))
    op.add_column("ai_usage_records", sa.Column("cached_response", sa.JSON, nullable=True))

    # ai_usage_records: unique constraint (need batch on SQLite)
    if _dialect() == "sqlite":
        with op.batch_alter_table("ai_usage_records") as batch_op:
            batch_op.create_unique_constraint("uq_ai_usage_installation_request", ["installation_id", "request_id"])
    else:
        op.create_unique_constraint("uq_ai_usage_installation_request", "ai_usage_records", ["installation_id", "request_id"])

    # license_ai_model_routes: add workload column
    op.add_column("license_ai_model_routes", sa.Column("workload", sa.String(64), nullable=False, server_default="incident_diagnosis"))

    # Drop old one-default-per-license partial unique index
    if _dialect() == "sqlite":
        with op.batch_alter_table("license_ai_model_routes") as batch_op:
            batch_op.drop_index("uq_license_ai_model_routes_one_default")
    else:
        op.drop_index("uq_license_ai_model_routes_one_default", table_name="license_ai_model_routes")

    # Backfill workload from associated AIModelRoute
    op.execute(
        sa.text(
            "UPDATE license_ai_model_routes SET workload = "
            "COALESCE((SELECT ai_model_routes.workload FROM ai_model_routes "
            "WHERE ai_model_routes.route_id = license_ai_model_routes.route_id), 'incident_diagnosis')"
        )
    )

    # license_ai_model_routes: new unique constraint (license_id, workload)
    if _dialect() == "sqlite":
        with op.batch_alter_table("license_ai_model_routes") as batch_op:
            batch_op.create_unique_constraint("uq_license_ai_model_routes_workload", ["license_id", "workload"])
    else:
        op.create_unique_constraint("uq_license_ai_model_routes_workload", "license_ai_model_routes", ["license_id", "workload"])


def downgrade() -> None:
    if _dialect() == "sqlite":
        with op.batch_alter_table("license_ai_model_routes") as batch_op:
            batch_op.drop_constraint("uq_license_ai_model_routes_workload", type_="unique")
        with op.batch_alter_table("ai_usage_records") as batch_op:
            batch_op.drop_constraint("uq_ai_usage_installation_request", type_="unique")
    else:
        op.drop_constraint("uq_license_ai_model_routes_workload", "license_ai_model_routes", type_="unique")
        op.drop_constraint("uq_ai_usage_installation_request", "ai_usage_records", type_="unique")

    # Restore old one-default partial index
    if _dialect() == "sqlite":
        with op.batch_alter_table("license_ai_model_routes") as batch_op:
            batch_op.create_index(
                "uq_license_ai_model_routes_one_default",
                ["license_id"],
                unique=True,
                sqlite_where=sa.text("is_default = 1"),
            )
    else:
        op.create_index(
            "uq_license_ai_model_routes_one_default",
            "license_ai_model_routes",
            ["license_id"],
            unique=True,
            postgresql_where=sa.text("is_default"),
        )

    # Drop added columns
    op.drop_column("license_ai_model_routes", "workload")
    op.drop_column("ai_usage_records", "cached_response")
    op.drop_column("ai_usage_records", "context_hash")
    op.drop_column("ai_usage_records", "workload")
    op.drop_column("ai_models", "structured_output_mode")
