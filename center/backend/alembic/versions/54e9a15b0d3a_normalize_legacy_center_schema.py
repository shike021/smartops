"""normalize legacy center schema

Revision ID: 54e9a15b0d3a
Revises: 7a38b0044507
Create Date: 2026-07-18 12:30:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect


revision: str = "54e9a15b0d3a"
down_revision: Union[str, Sequence[str], None] = "7a38b0044507"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _add_column_if_missing(table_name: str, column: sa.Column[object]) -> None:
    bind = op.get_bind()
    if column.name not in {column_info["name"] for column_info in inspect(bind).get_columns(table_name)}:
        op.add_column(table_name, column)


def _create_index_if_missing(name: str, table_name: str, columns: list[str], **kwargs: object) -> None:
    bind = op.get_bind()
    if name not in {index["name"] for index in inspect(bind).get_indexes(table_name)}:
        op.create_index(name, table_name, columns, **kwargs)


def _normalize_assets_credential_foreign_key() -> None:
    bind = op.get_bind()
    asset_columns = {column["name"] for column in inspect(bind).get_columns("assets")}
    has_column = "credential_id" in asset_columns
    has_foreign_key = any(
        foreign_key["constrained_columns"] == ["credential_id"]
        and foreign_key["referred_table"] == "credentials"
        and foreign_key["referred_columns"] == ["credential_id"]
        for foreign_key in inspect(bind).get_foreign_keys("assets")
    )
    if has_column and has_foreign_key:
        return

    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("assets", recreate="always") as batch_op:
            if not has_column:
                batch_op.add_column(sa.Column("credential_id", sa.String(length=64), nullable=True))
            if not has_foreign_key:
                batch_op.create_foreign_key(
                    "fk_assets_credential_id_credentials",
                    "credentials",
                    ["credential_id"],
                    ["credential_id"],
                )
        return

    if not has_column:
        op.add_column("assets", sa.Column("credential_id", sa.String(length=64), nullable=True))
    if not has_foreign_key:
        op.create_foreign_key(
            "fk_assets_credential_id_credentials",
            "assets",
            "credentials",
            ["credential_id"],
            ["credential_id"],
        )


def _normalize_action_verification_result() -> None:
    bind = op.get_bind()
    columns = {column["name"]: column for column in inspect(bind).get_columns("action_runs")}
    current = columns.get("verification_result")
    if current is None:
        op.add_column(
            "action_runs",
            sa.Column("verification_result", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
        )
        return

    op.execute(sa.text("UPDATE action_runs SET verification_result = '{}' WHERE verification_result IS NULL"))
    if current["nullable"]:
        if bind.dialect.name == "sqlite":
            with op.batch_alter_table("action_runs", recreate="always") as batch_op:
                batch_op.alter_column("verification_result", existing_type=sa.JSON(), nullable=False)
        else:
            op.alter_column("action_runs", "verification_result", existing_type=sa.JSON(), nullable=False)


def upgrade() -> None:
    _add_column_if_missing("users", sa.Column("role", sa.String(length=32), nullable=False, server_default="system_admin"))
    _normalize_assets_credential_foreign_key()
    _add_column_if_missing("assets", sa.Column("ssh_port", sa.Integer(), nullable=False, server_default="22"))
    _add_column_if_missing("approval_requests", sa.Column("params", sa.JSON(), nullable=False, server_default=sa.text("'{}'")))
    _normalize_action_verification_result()
    _add_column_if_missing("license_status", sa.Column("encrypted_license_token", sa.Text(), nullable=True))
    _add_column_if_missing("im_channels", sa.Column("signing_secret_encrypted", sa.Text(), nullable=True))
    _add_column_if_missing("collection_jobs", sa.Column("timezone", sa.String(length=64), nullable=False, server_default="Asia/Shanghai"))
    _add_column_if_missing("collection_jobs", sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=True))
    _add_column_if_missing("collection_jobs", sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True))
    _add_column_if_missing("collection_runs", sa.Column("trigger_source", sa.String(length=32), nullable=False, server_default="manual"))
    _add_column_if_missing("collection_runs", sa.Column("total_assets", sa.Integer(), nullable=False, server_default="0"))
    _add_column_if_missing("collection_runs", sa.Column("success_assets", sa.Integer(), nullable=False, server_default="0"))
    _add_column_if_missing("collection_runs", sa.Column("failed_assets", sa.Integer(), nullable=False, server_default="0"))
    _add_column_if_missing("collection_runs", sa.Column("error_summary", sa.Text(), nullable=True))
    _add_column_if_missing("collection_runs", sa.Column("last_enqueued_at", sa.DateTime(timezone=True), nullable=True))
    _add_column_if_missing("collection_runs", sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True))
    _add_column_if_missing("collection_runs", sa.Column("lease_token", sa.String(length=64), nullable=True))
    _create_index_if_missing(
        "uq_collection_runs_one_active_per_job",
        "collection_runs",
        ["job_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('queued', 'running')"),
        sqlite_where=sa.text("status IN ('queued', 'running')"),
    )
    _create_index_if_missing(
        "ix_notification_outbox_deliveries_status_updated",
        "notification_outbox_deliveries",
        ["status", "updated_at"],
    )


def downgrade() -> None:
    pass
