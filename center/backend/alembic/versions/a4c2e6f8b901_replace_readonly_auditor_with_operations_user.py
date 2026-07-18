"""replace readonly auditor with operations user

Revision ID: a4c2e6f8b901
Revises: 9b1c7d4e2a60
"""
from alembic import op


revision = "a4c2e6f8b901"
down_revision = "9b1c7d4e2a60"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("UPDATE users SET role = 'operations_user' WHERE role = 'readonly_auditor'")


def downgrade() -> None:
    op.execute("UPDATE users SET role = 'readonly_auditor' WHERE role = 'operations_user'")
