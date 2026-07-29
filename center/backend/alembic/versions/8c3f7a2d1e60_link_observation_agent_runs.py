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


def upgrade() -> None:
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
