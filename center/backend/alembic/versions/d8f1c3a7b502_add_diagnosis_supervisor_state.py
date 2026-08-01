"""add diagnosis supervisor state and analysis provenance

Revision ID: d8f1c3a7b502
Revises: a6c2e7f9d401
Create Date: 2026-08-01 10:00:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d8f1c3a7b502"
down_revision: Union[str, Sequence[str], None] = "a6c2e7f9d401"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "agent_supervisor_states",
        sa.Column("session_id", sa.String(length=64), nullable=False),
        sa.Column("workflow_kind", sa.String(length=64), nullable=False),
        sa.Column("stage", sa.String(length=64), nullable=False),
        sa.Column("diagnosis_round", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column(
            "max_diagnosis_rounds",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("2"),
        ),
        sa.Column("pending_task_id", sa.String(length=64), nullable=True),
        sa.Column(
            "last_consumed_event_sequence",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "diagnosis_round >= 0",
            name="ck_agent_supervisor_diagnosis_round_nonnegative",
        ),
        sa.CheckConstraint(
            "max_diagnosis_rounds >= 0",
            name="ck_agent_supervisor_max_diagnosis_rounds_nonnegative",
        ),
        sa.CheckConstraint(
            "diagnosis_round <= max_diagnosis_rounds",
            name="ck_agent_supervisor_diagnosis_round_bounded",
        ),
        sa.CheckConstraint(
            "last_consumed_event_sequence >= 0",
            name="ck_agent_supervisor_event_sequence_nonnegative",
        ),
        sa.CheckConstraint("version > 0", name="ck_agent_supervisor_version_positive"),
        sa.ForeignKeyConstraint(["pending_task_id"], ["agent_tasks.task_id"]),
        sa.ForeignKeyConstraint(["session_id"], ["agent_sessions.session_id"]),
        sa.PrimaryKeyConstraint("session_id"),
    )

    with op.batch_alter_table("ai_analysis_records") as batch_op:
        batch_op.add_column(sa.Column("agent_task_id", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("evidence_revision", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("diagnosis_round", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("request_id", sa.String(length=128), nullable=True))
        batch_op.add_column(
            sa.Column("is_final", sa.Boolean(), nullable=False, server_default=sa.true())
        )
        batch_op.add_column(sa.Column("prompt_version", sa.String(length=64), nullable=True))
        batch_op.create_foreign_key(
            "fk_ai_analysis_records_agent_task_id",
            "agent_tasks",
            ["agent_task_id"],
            ["task_id"],
        )

    op.create_index(
        "ix_ai_analysis_records_incident_final",
        "ai_analysis_records",
        ["incident_id", "evidence_revision", "is_final"],
    )
    op.create_index(
        "uq_ai_analysis_records_request_id",
        "ai_analysis_records",
        ["request_id"],
        unique=True,
    )
    op.create_index(
        "uq_ai_analysis_records_agent_task_id",
        "ai_analysis_records",
        ["agent_task_id"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("uq_ai_analysis_records_agent_task_id", table_name="ai_analysis_records")
    op.drop_index("uq_ai_analysis_records_request_id", table_name="ai_analysis_records")
    op.drop_index("ix_ai_analysis_records_incident_final", table_name="ai_analysis_records")

    with op.batch_alter_table("ai_analysis_records") as batch_op:
        batch_op.drop_constraint("fk_ai_analysis_records_agent_task_id", type_="foreignkey")
        batch_op.drop_column("prompt_version")
        batch_op.drop_column("is_final")
        batch_op.drop_column("request_id")
        batch_op.drop_column("diagnosis_round")
        batch_op.drop_column("evidence_revision")
        batch_op.drop_column("agent_task_id")

    op.drop_table("agent_supervisor_states")
