"""add three-stage execution workflow foundation

Revision ID: 0c8d4e6f2a91
Revises: e4b7c9d2a610
Create Date: 2026-08-29 00:20:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0c8d4e6f2a91"
down_revision: Union[str, Sequence[str], None] = "e4b7c9d2a610"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("execution_tasks") as batch:
        batch.add_column(sa.Column("requested_by_user_id", sa.Integer(), nullable=True))
        batch.add_column(
            sa.Column("current_phase", sa.String(length=32), nullable=False, server_default="planning")
        )
        batch.add_column(sa.Column("active_plan_id", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("version", sa.Integer(), nullable=False, server_default="1"))
        batch.add_column(
            sa.Column("last_event_sequence", sa.Integer(), nullable=False, server_default="0")
        )
        batch.add_column(sa.Column("failure_category", sa.String(length=64), nullable=True))
        batch.create_foreign_key(
            "fk_execution_tasks_requested_by_user",
            "users",
            ["requested_by_user_id"],
            ["id"],
        )

    with op.batch_alter_table("approval_requests") as batch:
        batch.add_column(sa.Column("plan_id", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("plan_hash", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("policy_version", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("policy_hash", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("decided_by_user_id", sa.Integer(), nullable=True))
        batch.create_foreign_key(
            "fk_approval_requests_decided_by_user",
            "users",
            ["decided_by_user_id"],
            ["id"],
        )

    with op.batch_alter_table("action_runs") as batch:
        batch.add_column(sa.Column("session_id", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("plan_id", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("grant_id", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("agent_task_id", sa.String(length=64), nullable=True))
        batch.add_column(
            sa.Column("result_summary", sa.JSON(), nullable=False, server_default=sa.text("'{}'"))
        )
        batch.add_column(
            sa.Column("output_redacted", sa.Boolean(), nullable=False, server_default=sa.true())
        )
        batch.create_foreign_key(
            "fk_action_runs_session",
            "agent_sessions",
            ["session_id"],
            ["session_id"],
        )
        batch.create_foreign_key(
            "fk_action_runs_agent_task",
            "agent_tasks",
            ["agent_task_id"],
            ["task_id"],
        )

    op.create_table(
        "agent_codex_runs",
        sa.Column("codex_run_id", sa.String(length=64), primary_key=True),
        sa.Column("execution_task_id", sa.String(length=64), nullable=False),
        sa.Column("session_id", sa.String(length=64), nullable=True),
        sa.Column("agent_task_id", sa.String(length=64), nullable=True),
        sa.Column("phase", sa.String(length=32), nullable=False),
        sa.Column("thread_id", sa.String(length=128), nullable=True),
        sa.Column("turn_id", sa.String(length=128), nullable=True),
        sa.Column("model_alias", sa.String(length=128), nullable=False),
        sa.Column("context_hash", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="created"),
        sa.Column("token_usage", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("error_category", sa.String(length=64), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["execution_task_id"], ["execution_tasks.execution_task_id"]),
        sa.ForeignKeyConstraint(["session_id"], ["agent_sessions.session_id"]),
        sa.ForeignKeyConstraint(["agent_task_id"], ["agent_tasks.task_id"]),
        sa.UniqueConstraint(
            "execution_task_id",
            "phase",
            "context_hash",
            name="uq_agent_codex_runs_task_phase_context",
        ),
    )
    op.create_index(
        "ix_agent_codex_runs_task_created",
        "agent_codex_runs",
        ["execution_task_id", "created_at"],
        unique=False,
    )

    op.create_table(
        "execution_plan_snapshots",
        sa.Column("plan_id", sa.String(length=64), primary_key=True),
        sa.Column("execution_task_id", sa.String(length=64), nullable=False),
        sa.Column("plan_version", sa.Integer(), nullable=False),
        sa.Column("plan_hash", sa.String(length=64), nullable=False),
        sa.Column("objective", sa.Text(), nullable=False),
        sa.Column("asset_ids", sa.JSON(), nullable=False, server_default=sa.text("'[]'")),
        sa.Column("steps", sa.JSON(), nullable=False, server_default=sa.text("'[]'")),
        sa.Column("tool_intents", sa.JSON(), nullable=False, server_default=sa.text("'[]'")),
        sa.Column("command_scope", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("required_privilege", sa.String(length=32), nullable=False),
        sa.Column("expected_results", sa.JSON(), nullable=False, server_default=sa.text("'[]'")),
        sa.Column("verification_rules", sa.JSON(), nullable=False, server_default=sa.text("'[]'")),
        sa.Column("stop_conditions", sa.JSON(), nullable=False, server_default=sa.text("'[]'")),
        sa.Column("evidence_revision", sa.Integer(), nullable=True),
        sa.Column("context_hash", sa.String(length=64), nullable=False),
        sa.Column("created_by_run_id", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["execution_task_id"], ["execution_tasks.execution_task_id"]),
        sa.ForeignKeyConstraint(["created_by_run_id"], ["agent_codex_runs.codex_run_id"]),
        sa.UniqueConstraint(
            "execution_task_id",
            "plan_version",
            name="uq_execution_plan_snapshots_task_version",
        ),
        sa.UniqueConstraint(
            "execution_task_id",
            "context_hash",
            name="uq_execution_plan_snapshots_task_context",
        ),
    )
    op.create_index(
        "ix_execution_plan_snapshots_task_created",
        "execution_plan_snapshots",
        ["execution_task_id", "created_at"],
        unique=False,
    )

    op.create_table(
        "risk_assessments",
        sa.Column("risk_assessment_id", sa.String(length=64), primary_key=True),
        sa.Column("execution_task_id", sa.String(length=64), nullable=False),
        sa.Column("plan_id", sa.String(length=64), nullable=False),
        sa.Column("plan_hash", sa.String(length=64), nullable=False),
        sa.Column("suggested_risk", sa.String(length=16), nullable=False),
        sa.Column("effective_risk", sa.String(length=16), nullable=False),
        sa.Column("proposal", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("factors", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("policy_version", sa.String(length=64), nullable=False),
        sa.Column("policy_hash", sa.String(length=64), nullable=False),
        sa.Column("context_hash", sa.String(length=64), nullable=False),
        sa.Column("created_by_run_id", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "suggested_risk IN ('R0', 'R1', 'R2', 'R3')",
            name="ck_risk_assessments_suggested_risk",
        ),
        sa.CheckConstraint(
            "effective_risk IN ('R0', 'R1', 'R2', 'R3')",
            name="ck_risk_assessments_effective_risk",
        ),
        sa.ForeignKeyConstraint(["execution_task_id"], ["execution_tasks.execution_task_id"]),
        sa.ForeignKeyConstraint(["plan_id"], ["execution_plan_snapshots.plan_id"]),
        sa.ForeignKeyConstraint(["created_by_run_id"], ["agent_codex_runs.codex_run_id"]),
        sa.UniqueConstraint(
            "execution_task_id",
            "plan_hash",
            "policy_hash",
            name="uq_risk_assessments_task_plan_policy",
        ),
    )
    op.create_index(
        "ix_risk_assessments_task_created",
        "risk_assessments",
        ["execution_task_id", "created_at"],
        unique=False,
    )

    op.create_table(
        "execution_grants",
        sa.Column("grant_id", sa.String(length=64), primary_key=True),
        sa.Column("execution_task_id", sa.String(length=64), nullable=False),
        sa.Column("plan_id", sa.String(length=64), nullable=False),
        sa.Column("plan_hash", sa.String(length=64), nullable=False),
        sa.Column("risk_assessment_id", sa.String(length=64), nullable=True),
        sa.Column("asset_ids", sa.JSON(), nullable=False, server_default=sa.text("'[]'")),
        sa.Column("allowed_tools", sa.JSON(), nullable=False, server_default=sa.text("'[]'")),
        sa.Column("allowed_commands", sa.JSON(), nullable=False, server_default=sa.text("'[]'")),
        sa.Column("allowed_paths", sa.JSON(), nullable=False, server_default=sa.text("'[]'")),
        sa.Column(
            "allowed_network_targets", sa.JSON(), nullable=False, server_default=sa.text("'[]'")
        ),
        sa.Column("max_privilege", sa.String(length=32), nullable=False),
        sa.Column("max_tool_calls", sa.Integer(), nullable=False),
        sa.Column("tool_call_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("timeout_seconds", sa.Integer(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("issued_by", sa.String(length=128), nullable=False),
        sa.Column("approval_request_id", sa.String(length=64), nullable=True),
        sa.Column("grant_hash", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "status IN ('active', 'consumed', 'revoked', 'expired')",
            name="ck_execution_grants_status",
        ),
        sa.ForeignKeyConstraint(["execution_task_id"], ["execution_tasks.execution_task_id"]),
        sa.ForeignKeyConstraint(["plan_id"], ["execution_plan_snapshots.plan_id"]),
        sa.ForeignKeyConstraint(["risk_assessment_id"], ["risk_assessments.risk_assessment_id"]),
        sa.ForeignKeyConstraint(["approval_request_id"], ["approval_requests.approval_request_id"]),
        sa.UniqueConstraint("grant_hash", name="uq_execution_grants_hash"),
    )
    op.create_index(
        "ix_execution_grants_task_status",
        "execution_grants",
        ["execution_task_id", "status"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_execution_grants_task_status", table_name="execution_grants")
    op.drop_table("execution_grants")
    op.drop_index("ix_risk_assessments_task_created", table_name="risk_assessments")
    op.drop_table("risk_assessments")
    op.drop_index(
        "ix_execution_plan_snapshots_task_created",
        table_name="execution_plan_snapshots",
    )
    op.drop_table("execution_plan_snapshots")
    op.drop_index("ix_agent_codex_runs_task_created", table_name="agent_codex_runs")
    op.drop_table("agent_codex_runs")

    with op.batch_alter_table("action_runs") as batch:
        batch.drop_constraint("fk_action_runs_agent_task", type_="foreignkey")
        batch.drop_constraint("fk_action_runs_session", type_="foreignkey")
        batch.drop_column("output_redacted")
        batch.drop_column("result_summary")
        batch.drop_column("agent_task_id")
        batch.drop_column("grant_id")
        batch.drop_column("plan_id")
        batch.drop_column("session_id")

    with op.batch_alter_table("approval_requests") as batch:
        batch.drop_constraint("fk_approval_requests_decided_by_user", type_="foreignkey")
        batch.drop_column("decided_by_user_id")
        batch.drop_column("policy_hash")
        batch.drop_column("policy_version")
        batch.drop_column("plan_hash")
        batch.drop_column("plan_id")

    with op.batch_alter_table("execution_tasks") as batch:
        batch.drop_constraint("fk_execution_tasks_requested_by_user", type_="foreignkey")
        batch.drop_column("failure_category")
        batch.drop_column("last_event_sequence")
        batch.drop_column("version")
        batch.drop_column("active_plan_id")
        batch.drop_column("current_phase")
        batch.drop_column("requested_by_user_id")
