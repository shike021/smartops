"""add risk policy versions

Revision ID: b8e2d4f6a901
Revises: a7d4c2e9b106
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b8e2d4f6a901"
down_revision: Union[str, Sequence[str], None] = "a7d4c2e9b106"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "risk_policy_versions",
        sa.Column("policy_version", sa.String(length=64), nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("document", sa.JSON(), nullable=False),
        sa.Column("policy_hash", sa.String(length=64), nullable=False),
        sa.Column("created_by_user_id", sa.Integer(), nullable=True),
        sa.Column("published_by_user_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('draft', 'published', 'superseded')",
            name="ck_risk_policy_versions_status",
        ),
        sa.CheckConstraint("version_number >= 2", name="ck_risk_policy_versions_version_number"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["published_by_user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("policy_version"),
        sa.UniqueConstraint("version_number"),
    )
    op.create_index(
        "uq_risk_policy_versions_one_draft",
        "risk_policy_versions",
        ["status"],
        unique=True,
        postgresql_where=sa.text("status = 'draft'"),
        sqlite_where=sa.text("status = 'draft'"),
    )
    op.create_index(
        "uq_risk_policy_versions_one_published",
        "risk_policy_versions",
        ["status"],
        unique=True,
        postgresql_where=sa.text("status = 'published'"),
        sqlite_where=sa.text("status = 'published'"),
    )


def downgrade() -> None:
    op.drop_index("uq_risk_policy_versions_one_published", table_name="risk_policy_versions")
    op.drop_index("uq_risk_policy_versions_one_draft", table_name="risk_policy_versions")
    op.drop_table("risk_policy_versions")
