"""link observation agent tasks to durable collection results

Revision ID: 8c3f7a2d1e60
Revises: 6d9e4a1c2b70
"""

from alembic import op
import sqlalchemy as sa


revision = "8c3f7a2d1e60"
down_revision = "6d9e4a1c2b70"
branch_labels = None
depends_on = None

_OLD_AGENT_TASK_STATUSES = (
    "queued", "claimed", "running", "succeeded", "retryable", "failed", "cancelled"
)
_NEW_AGENT_TASK_STATUSES = (
    "queued", "claimed", "running", "waiting_external", "succeeded", "retryable", "failed", "cancelled"
)


def _status_constraint(statuses: tuple[str, ...]) -> str:
    return f"status IN ({', '.join(repr(status) for status in statuses)})"


def upgrade() -> None:
    with op.batch_alter_table("agent_tasks") as batch:
        batch.drop_constraint("ck_agent_tasks_status", type_="check")
        batch.create_check_constraint(
            "ck_agent_tasks_status",
            _status_constraint(_NEW_AGENT_TASK_STATUSES),
        )
    with op.batch_alter_table("collection_runs") as batch:
        batch.add_column(sa.Column("agent_task_id", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("agent_event_id", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("agent_event_published_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(
            sa.Column(
                "requested_checks",
                sa.JSON(),
                nullable=False,
                server_default=sa.text("'[]'"),
            )
        )
        batch.add_column(
            sa.Column(
                "asset_results",
                sa.JSON(),
                nullable=False,
                server_default=sa.text("'[]'"),
            )
        )
        batch.add_column(
            sa.Column(
                "evidence_refs",
                sa.JSON(),
                nullable=False,
                server_default=sa.text("'[]'"),
            )
        )
        batch.create_foreign_key(
            "fk_collection_runs_agent_task_id",
            "agent_tasks",
            ["agent_task_id"],
            ["task_id"],
        )
        batch.create_index(
            "uq_collection_runs_agent_task_id",
            ["agent_task_id"],
            unique=True,
        )
        batch.create_index(
            "uq_collection_runs_agent_event_id",
            ["agent_event_id"],
            unique=True,
        )
    with op.batch_alter_table("log_events") as batch:
        batch.add_column(sa.Column("collection_run_id", sa.String(length=64), nullable=True))
        batch.create_foreign_key(
            "fk_log_events_collection_run_id",
            "collection_runs",
            ["collection_run_id"],
            ["run_id"],
        )
        batch.create_index(
            "ix_log_events_collection_run_id",
            ["collection_run_id"],
            unique=False,
        )


def downgrade() -> None:
    with op.batch_alter_table("log_events") as batch:
        batch.drop_index("ix_log_events_collection_run_id")
        batch.drop_constraint(
            "fk_log_events_collection_run_id",
            type_="foreignkey",
        )
        batch.drop_column("collection_run_id")
    with op.batch_alter_table("collection_runs") as batch:
        batch.drop_index("uq_collection_runs_agent_event_id")
        batch.drop_index("uq_collection_runs_agent_task_id")
        batch.drop_constraint(
            "fk_collection_runs_agent_task_id",
            type_="foreignkey",
        )
        batch.drop_column("evidence_refs")
        batch.drop_column("asset_results")
        batch.drop_column("requested_checks")
        batch.drop_column("agent_event_published_at")
        batch.drop_column("agent_event_id")
        batch.drop_column("agent_task_id")
    op.execute(
        "UPDATE agent_steps SET status = 'failed', ended_at = CURRENT_TIMESTAMP "
        "WHERE status = 'waiting_external'"
    )
    op.execute(
        "UPDATE agent_sessions SET status = 'failed', ended_at = CURRENT_TIMESTAMP "
        "WHERE session_id IN (SELECT session_id FROM agent_tasks "
        "WHERE status = 'waiting_external')"
    )
    op.execute(
        "UPDATE agent_tasks SET status = 'failed', error_category = "
        "'migration_downgrade_waiting_external' WHERE status = 'waiting_external'"
    )
    with op.batch_alter_table("agent_tasks") as batch:
        batch.drop_constraint("ck_agent_tasks_status", type_="check")
        batch.create_check_constraint(
            "ck_agent_tasks_status",
            _status_constraint(_OLD_AGENT_TASK_STATUSES),
        )
