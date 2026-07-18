"""add typed credentials and asset credential bindings

Revision ID: c8e6f1a4d903
Revises: b3a5d7e9f102
Create Date: 2026-07-18 16:00:00.000000
"""
from __future__ import annotations

from datetime import datetime
from hashlib import sha256
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect


revision: str = "c8e6f1a4d903"
down_revision: Union[str, Sequence[str], None] = "b3a5d7e9f102"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _bindings_table() -> sa.TableClause:
    return sa.table(
        "asset_credential_bindings",
        sa.column("binding_id", sa.String),
        sa.column("asset_id", sa.String),
        sa.column("credential_id", sa.String),
        sa.column("protocol", sa.String),
        sa.column("purpose", sa.String),
        sa.column("username_override", sa.String),
        sa.column("is_default", sa.Boolean),
        sa.column("created_at", sa.DateTime),
        sa.column("updated_at", sa.DateTime),
    )


def _default_ssh_bindings_query() -> sa.Select:
    bindings = _bindings_table()
    return sa.select(bindings.c.asset_id).where(
        bindings.c.protocol == "ssh",
        bindings.c.is_default.is_(True),
    )


def upgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)
    credential_columns = {column["name"] for column in inspector.get_columns("credentials")}
    if "is_active" not in credential_columns:
        op.add_column("credentials", sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()))
    timestamp_columns = {"created_at", "updated_at"} - credential_columns
    if bind.dialect.name == "sqlite":
        for column_name in sorted(timestamp_columns):
            op.add_column("credentials", sa.Column(column_name, sa.DateTime(), nullable=True))
        if timestamp_columns:
            bind.execute(sa.text("UPDATE credentials SET created_at = COALESCE(created_at, CURRENT_TIMESTAMP), updated_at = COALESCE(updated_at, CURRENT_TIMESTAMP)"))
            with op.batch_alter_table("credentials") as batch_op:
                for column_name in sorted(timestamp_columns):
                    batch_op.alter_column(column_name, existing_type=sa.DateTime(), nullable=False)
    else:
        for column_name in sorted(timestamp_columns):
            op.add_column(
                "credentials",
                sa.Column(column_name, sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
            )

    tables = set(inspector.get_table_names())
    if "asset_credential_bindings" not in tables:
        op.create_table(
            "asset_credential_bindings",
            sa.Column("binding_id", sa.String(length=64), nullable=False),
            sa.Column("asset_id", sa.String(length=64), nullable=False),
            sa.Column("credential_id", sa.String(length=64), nullable=False),
            sa.Column("protocol", sa.String(length=32), nullable=False),
            sa.Column("purpose", sa.String(length=64), nullable=False),
            sa.Column("username_override", sa.String(length=255), nullable=True),
            sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["asset_id"], ["assets.asset_id"]),
            sa.ForeignKeyConstraint(["credential_id"], ["credentials.credential_id"]),
            sa.PrimaryKeyConstraint("binding_id"),
            sa.UniqueConstraint("asset_id", "credential_id", "protocol", "purpose", name="uq_asset_credential_binding"),
        )
        op.create_index(
            "uq_asset_credential_binding_default",
            "asset_credential_bindings",
            ["asset_id", "protocol"],
            unique=True,
            postgresql_where=sa.text("is_default"),
            sqlite_where=sa.text("is_default = 1"),
        )

    now = datetime.utcnow()
    credentials = {row[0] for row in bind.execute(sa.text("SELECT credential_id FROM credentials"))}
    existing_asset_ids = {
        row[0]
        for row in bind.execute(_default_ssh_bindings_query())
    }
    bindings = _bindings_table()
    rows = []
    for asset_id, credential_id in bind.execute(sa.text("SELECT asset_id, credential_id FROM assets WHERE credential_id IS NOT NULL")):
        if credential_id not in credentials or asset_id in existing_asset_ids:
            continue
        rows.append(
            {
                "binding_id": f"binding_{sha256(str(asset_id).encode()).hexdigest()[:48]}",
                "asset_id": asset_id,
                "credential_id": credential_id,
                "protocol": "ssh",
                "purpose": "default",
                "username_override": None,
                "is_default": True,
                "created_at": now,
                "updated_at": now,
            }
        )
    if rows:
        bind.execute(sa.insert(bindings), rows)


def downgrade() -> None:
    pass
