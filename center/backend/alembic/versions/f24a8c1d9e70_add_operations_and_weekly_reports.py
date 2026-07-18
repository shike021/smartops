"""add structured operations and weekly reports

Revision ID: f24a8c1d9e70
Revises: e1f4d2c9b705
Create Date: 2026-07-18 14:00:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f24a8c1d9e70"
down_revision: Union[str, Sequence[str], None] = "e1f4d2c9b705"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    _add_audit_columns()
    _add_reporting_timestamps()
    _extend_weekly_reports()


def downgrade() -> None:
    op.drop_index("uq_weekly_reports_scheduled_week", table_name="weekly_reports")
    for index_name in (
        "ix_system_audit_logs_created_at",
        "ix_system_audit_logs_actor_name",
        "ix_system_audit_logs_source",
        "ix_system_audit_logs_action",
        "ix_system_audit_logs_result",
        "ix_system_audit_logs_object",
    ):
        op.drop_index(index_name, table_name="system_audit_logs")

    for column_name in (
        "summary",
        "source_ip",
        "risk_level",
        "result",
        "object_id",
        "object_type",
        "action",
        "request_id",
        "source",
        "actor_role",
        "actor_name",
        "actor_id",
    ):
        op.drop_column("system_audit_logs", column_name)

    for table_name, columns in (
        ("incidents", ("resolved_at", "updated_at", "created_at")),
        ("approval_requests", ("decided_at", "updated_at", "created_at")),
        ("action_runs", ("updated_at", "ended_at", "started_at", "created_at")),
        ("collection_jobs", ("updated_at",)),
        ("collection_runs", ("updated_at", "created_at")),
    ):
        for column_name in columns:
            op.drop_column(table_name, column_name)

    for column_name in (
        "updated_at",
        "created_at",
        "generation_source",
        "generation_status",
        "stats",
        "content_html",
        "week_end",
    ):
        op.drop_column("weekly_reports", column_name)


def _add_audit_columns() -> None:
    columns = (
        sa.Column("actor_id", sa.String(length=128), nullable=True),
        sa.Column("actor_name", sa.String(length=128), nullable=False, server_default="系统"),
        sa.Column("actor_role", sa.String(length=32), nullable=True),
        sa.Column("source", sa.String(length=32), nullable=False, server_default="legacy"),
        sa.Column("request_id", sa.String(length=128), nullable=True),
        sa.Column("action", sa.String(length=128), nullable=True),
        sa.Column("object_type", sa.String(length=64), nullable=True),
        sa.Column("object_id", sa.String(length=128), nullable=True),
        sa.Column("result", sa.String(length=32), nullable=False, server_default="neutral"),
        sa.Column("risk_level", sa.String(length=16), nullable=True),
        sa.Column("source_ip", sa.String(length=64), nullable=True),
        sa.Column("summary", sa.String(length=512), nullable=True),
    )
    for column in columns:
        op.add_column("system_audit_logs", column)

    op.create_index("ix_system_audit_logs_created_at", "system_audit_logs", ["created_at"])
    op.create_index("ix_system_audit_logs_actor_name", "system_audit_logs", ["actor_name"])
    op.create_index("ix_system_audit_logs_source", "system_audit_logs", ["source"])
    op.create_index("ix_system_audit_logs_action", "system_audit_logs", ["action"])
    op.create_index("ix_system_audit_logs_result", "system_audit_logs", ["result"])
    op.create_index("ix_system_audit_logs_object", "system_audit_logs", ["object_type", "object_id"])


def _add_reporting_timestamps() -> None:
    for table_name, columns in (
        (
            "incidents",
            (
                sa.Column("created_at", sa.DateTime(), nullable=True),
                sa.Column("updated_at", sa.DateTime(), nullable=True),
                sa.Column("resolved_at", sa.DateTime(), nullable=True),
            ),
        ),
        (
            "approval_requests",
            (
                sa.Column("created_at", sa.DateTime(), nullable=True),
                sa.Column("updated_at", sa.DateTime(), nullable=True),
                sa.Column("decided_at", sa.DateTime(), nullable=True),
            ),
        ),
        (
            "action_runs",
            (
                sa.Column("created_at", sa.DateTime(), nullable=True),
                sa.Column("started_at", sa.DateTime(), nullable=True),
                sa.Column("ended_at", sa.DateTime(), nullable=True),
                sa.Column("updated_at", sa.DateTime(), nullable=True),
            ),
        ),
        ("collection_jobs", (sa.Column("updated_at", sa.DateTime(), nullable=True),)),
        (
            "collection_runs",
            (
                sa.Column("created_at", sa.DateTime(), nullable=True),
                sa.Column("updated_at", sa.DateTime(), nullable=True),
            ),
        ),
    ):
        for column in columns:
            op.add_column(table_name, column)

    op.execute("UPDATE collection_jobs SET updated_at = created_at WHERE updated_at IS NULL")
    op.execute(
        "UPDATE collection_runs SET created_at = COALESCE(started_at, ended_at), "
        "updated_at = COALESCE(ended_at, started_at)"
    )


def _extend_weekly_reports() -> None:
    op.add_column("weekly_reports", sa.Column("week_end", sa.DateTime(), nullable=True))
    op.add_column("weekly_reports", sa.Column("content_html", sa.Text(), nullable=False, server_default=""))
    op.add_column("weekly_reports", sa.Column("stats", sa.JSON(), nullable=False, server_default=sa.text("'{}'")))
    op.add_column(
        "weekly_reports",
        sa.Column("generation_status", sa.String(length=32), nullable=False, server_default="completed"),
    )
    op.add_column(
        "weekly_reports",
        sa.Column("generation_source", sa.String(length=32), nullable=False, server_default="legacy"),
    )
    op.add_column("weekly_reports", sa.Column("created_at", sa.DateTime(), nullable=True))
    op.add_column("weekly_reports", sa.Column("updated_at", sa.DateTime(), nullable=True))
    op.execute("UPDATE weekly_reports SET created_at = week_start, updated_at = week_start")
    op.create_index(
        "uq_weekly_reports_scheduled_week",
        "weekly_reports",
        ["week_start"],
        unique=True,
        sqlite_where=sa.text("generation_source = 'scheduler'"),
        postgresql_where=sa.text("generation_source = 'scheduler'"),
    )
