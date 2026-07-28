"""add agent runtime foundation

Revision ID: f2b7c3a9d104
Revises: d6f4b2a9c803
Create Date: 2026-07-28 15:00:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f2b7c3a9d104"
down_revision: Union[str, Sequence[str], None] = "d6f4b2a9c803"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "agent_sessions",
        sa.Column("session_id", sa.String(length=64), primary_key=True),
        sa.Column("kind", sa.String(length=64), nullable=False),
        sa.Column("goal", sa.Text(), nullable=False),
        sa.Column("trigger_source", sa.String(length=64), nullable=False),
        sa.Column("incident_id", sa.String(length=64), nullable=True),
        sa.Column("asset_ids", sa.JSON(), nullable=False, server_default=sa.text("'[]'")),
        sa.Column("evidence_revision", sa.Integer(), nullable=True),
        sa.Column("runtime_mode", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="created"),
        sa.Column("risk_level", sa.String(length=16), nullable=True),
        sa.Column("step_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("model_call_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_event_sequence", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("deadline_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["incident_id"], ["incidents.incident_id"]),
        sa.CheckConstraint("substr(session_id, 1, 4) = 'ags_'", name="ck_agent_sessions_id_prefix"),
        sa.CheckConstraint(
            "status IN ('created', 'running', 'waiting_approval', 'waiting_retry', 'verifying', "
            "'completed', 'blocked', 'failed', 'cancelled')",
            name="ck_agent_sessions_status",
        ),
    )
    op.create_index("ix_agent_sessions_incident_status", "agent_sessions", ["incident_id", "status"])

    op.create_table(
        "agent_tasks",
        sa.Column("task_id", sa.String(length=64), primary_key=True),
        sa.Column("session_id", sa.String(length=64), nullable=False),
        sa.Column("agent_type", sa.String(length=32), nullable=False),
        sa.Column("objective", sa.Text(), nullable=False),
        sa.Column("input_refs", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("idempotency_key", sa.String(length=255), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="queued"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_enqueued_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_token", sa.String(length=64), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_category", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["session_id"], ["agent_sessions.session_id"]),
        sa.UniqueConstraint("idempotency_key", name="uq_agent_tasks_idempotency_key"),
        sa.UniqueConstraint("task_id", "session_id", name="uq_agent_tasks_task_session"),
        sa.CheckConstraint("substr(task_id, 1, 7) = 'agtask_'", name="ck_agent_tasks_id_prefix"),
        sa.CheckConstraint(
            "agent_type IN ('supervisor', 'observation', 'detection', 'diagnosis', 'approval', "
            "'execution_verification', 'interaction')",
            name="ck_agent_tasks_agent_type",
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'claimed', 'running', 'succeeded', 'retryable', 'failed', 'cancelled')",
            name="ck_agent_tasks_status",
        ),
    )
    op.create_index("ix_agent_tasks_dispatch", "agent_tasks", ["status", "next_attempt_at"])

    op.create_table(
        "agent_steps",
        sa.Column("step_id", sa.String(length=64), primary_key=True),
        sa.Column("session_id", sa.String(length=64), nullable=False),
        sa.Column("task_id", sa.String(length=64), nullable=False),
        sa.Column("agent_type", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("input_summary", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("decision", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("output_summary", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("model_workload", sa.String(length=64), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["session_id"], ["agent_sessions.session_id"]),
        sa.ForeignKeyConstraint(["task_id"], ["agent_tasks.task_id"]),
        sa.ForeignKeyConstraint(
            ["task_id", "session_id"],
            ["agent_tasks.task_id", "agent_tasks.session_id"],
            name="fk_agent_steps_task_session",
        ),
        sa.CheckConstraint("substr(step_id, 1, 7) = 'agstep_'", name="ck_agent_steps_id_prefix"),
        sa.CheckConstraint(
            "agent_type IN ('supervisor', 'observation', 'detection', 'diagnosis', 'approval', "
            "'execution_verification', 'interaction')",
            name="ck_agent_steps_agent_type",
        ),
    )
    op.create_index("ix_agent_steps_session_created", "agent_steps", ["session_id", "created_at"])

    op.create_table(
        "agent_events",
        sa.Column("event_id", sa.String(length=64), primary_key=True),
        sa.Column("session_id", sa.String(length=64), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(length=128), nullable=False),
        sa.Column("producer", sa.String(length=32), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("correlation_id", sa.String(length=128), nullable=False),
        sa.Column("causation_id", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["session_id"], ["agent_sessions.session_id"]),
        sa.UniqueConstraint("session_id", "sequence", name="uq_agent_events_session_sequence"),
        sa.CheckConstraint("substr(event_id, 1, 6) = 'agevt_'", name="ck_agent_events_id_prefix"),
        sa.CheckConstraint("sequence > 0", name="ck_agent_events_sequence_positive"),
        sa.CheckConstraint(
            "producer IN ('supervisor', 'observation', 'detection', 'diagnosis', 'approval', "
            "'execution_verification', 'interaction')",
            name="ck_agent_events_producer",
        ),
    )
    op.create_index("ix_agent_events_session_sequence", "agent_events", ["session_id", "sequence"])

    op.create_table(
        "agent_tool_calls",
        sa.Column("tool_call_id", sa.String(length=64), primary_key=True),
        sa.Column("step_id", sa.String(length=64), nullable=False),
        sa.Column("tool_name", sa.String(length=128), nullable=False),
        sa.Column("tool_version", sa.String(length=64), nullable=False),
        sa.Column("risk_level", sa.String(length=16), nullable=False),
        sa.Column("input_hash", sa.String(length=64), nullable=False),
        sa.Column("output_summary", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("audit_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["step_id"], ["agent_steps.step_id"]),
        sa.ForeignKeyConstraint(["audit_id"], ["system_audit_logs.audit_id"]),
        sa.CheckConstraint("substr(tool_call_id, 1, 5) = 'agtc_'", name="ck_agent_tool_calls_id_prefix"),
        sa.CheckConstraint("risk_level IN ('R0', 'R1', 'R2', 'R3')", name="ck_agent_tool_calls_risk_level"),
    )
    op.create_index("ix_agent_tool_calls_step_created", "agent_tool_calls", ["step_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_agent_tool_calls_step_created", table_name="agent_tool_calls")
    op.drop_table("agent_tool_calls")
    op.drop_index("ix_agent_events_session_sequence", table_name="agent_events")
    op.drop_table("agent_events")
    op.drop_index("ix_agent_steps_session_created", table_name="agent_steps")
    op.drop_table("agent_steps")
    op.drop_index("ix_agent_tasks_dispatch", table_name="agent_tasks")
    op.drop_table("agent_tasks")
    op.drop_index("ix_agent_sessions_incident_status", table_name="agent_sessions")
    op.drop_table("agent_sessions")
