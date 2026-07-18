"""add asset catalog and asset CRUD support

Revision ID: b3a5d7e9f102
Revises: 54e9a15b0d3a
Create Date: 2026-07-18 14:00:00.000000
"""
from __future__ import annotations

from datetime import datetime
from hashlib import sha256
import re
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect


revision: str = "b3a5d7e9f102"
down_revision: Union[str, Sequence[str], None] = "54e9a15b0d3a"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_SAFE_PLATFORM_ID = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_BUILTINS = (
    ("host_linux", "Linux 主机", "host", ["SSH"], "execution"),
    ("nginx", "Nginx", "web", ["SSH"], "execution"),
    ("caddy", "Caddy", "web", ["SSH"], "execution"),
)


def upgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)
    tables = set(inspector.get_table_names())
    if "asset_platforms" not in tables:
        op.create_table(
            "asset_platforms",
            sa.Column("platform_id", sa.String(length=64), nullable=False),
            sa.Column("name", sa.String(length=128), nullable=False),
            sa.Column("category", sa.String(length=32), nullable=False),
            sa.Column("protocols", sa.JSON(), nullable=False),
            sa.Column("default_port", sa.Integer(), nullable=True),
            sa.Column("field_schema", sa.JSON(), nullable=False),
            sa.Column("capability_level", sa.String(length=32), nullable=False),
            sa.Column("builtin", sa.Boolean(), nullable=False),
            sa.Column("enabled", sa.Boolean(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.PrimaryKeyConstraint("platform_id"),
        )
    if "asset_nodes" not in tables:
        op.create_table(
            "asset_nodes",
            sa.Column("node_id", sa.String(length=64), nullable=False),
            sa.Column("name", sa.String(length=128), nullable=False),
            sa.Column("parent_id", sa.String(length=64), nullable=True),
            sa.Column("path", sa.String(length=1024), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["parent_id"], ["asset_nodes.node_id"]),
            sa.PrimaryKeyConstraint("node_id"),
            sa.UniqueConstraint("path"),
        )
    asset_columns = {column["name"] for column in inspector.get_columns("assets")}
    if "platform_id" not in asset_columns:
        op.add_column("assets", sa.Column("platform_id", sa.String(length=64), nullable=True))
    if "node_id" not in asset_columns:
        op.add_column("assets", sa.Column("node_id", sa.String(length=64), nullable=True))

    now = datetime.utcnow()
    platforms = sa.table(
        "asset_platforms",
        sa.column("platform_id", sa.String),
        sa.column("name", sa.String),
        sa.column("category", sa.String),
        sa.column("protocols", sa.JSON),
        sa.column("default_port", sa.Integer),
        sa.column("field_schema", sa.JSON),
        sa.column("capability_level", sa.String),
        sa.column("builtin", sa.Boolean),
        sa.column("enabled", sa.Boolean),
        sa.column("created_at", sa.DateTime),
        sa.column("updated_at", sa.DateTime),
    )
    nodes = sa.table(
        "asset_nodes",
        sa.column("node_id", sa.String),
        sa.column("name", sa.String),
        sa.column("parent_id", sa.String),
        sa.column("path", sa.String),
        sa.column("created_at", sa.DateTime),
        sa.column("updated_at", sa.DateTime),
    )
    if bind.execute(sa.text("SELECT 1 FROM asset_nodes WHERE node_id = 'node_default'")).first() is None:
        bind.execute(
            sa.insert(nodes),
            [{"node_id": "node_default", "name": "默认组织", "parent_id": None, "path": "默认组织", "created_at": now, "updated_at": now}],
        )
    builtin_rows = [
        {
            "platform_id": platform_id,
            "name": name,
            "category": category,
            "protocols": protocols,
            "default_port": 22,
            "field_schema": {},
            "capability_level": capability_level,
            "builtin": True,
            "enabled": True,
            "created_at": now,
            "updated_at": now,
        }
        for platform_id, name, category, protocols, capability_level in _BUILTINS
    ]
    existing_platforms = {row[0] for row in bind.execute(sa.text("SELECT platform_id FROM asset_platforms"))}
    missing_builtin_rows = [row for row in builtin_rows if row["platform_id"] not in existing_platforms]
    if missing_builtin_rows:
        bind.execute(sa.insert(platforms), missing_builtin_rows)
    existing_platforms.update(row["platform_id"] for row in builtin_rows)
    asset_types = [row[0] for row in bind.execute(sa.text("SELECT DISTINCT asset_type FROM assets"))]
    platform_by_asset_type: dict[str, str] = {}
    for asset_type in asset_types:
        asset_type = str(asset_type)
        platform_id = asset_type if _SAFE_PLATFORM_ID.fullmatch(asset_type) else f"legacy_{sha256(asset_type.encode()).hexdigest()[:48]}"
        platform_by_asset_type[asset_type] = platform_id
        if platform_id in existing_platforms:
            continue
        bind.execute(
            sa.insert(platforms),
            {
                "platform_id": platform_id,
                "name": f"历史资产类型 {asset_type}",
                "category": "host",
                "protocols": [],
                "default_port": None,
                "field_schema": {},
                "capability_level": "inventory",
                "builtin": True,
                "enabled": True,
                "created_at": now,
                "updated_at": now,
            },
        )
        existing_platforms.add(platform_id)
    for asset_type, platform_id in platform_by_asset_type.items():
        bind.execute(
            sa.text(
                "UPDATE assets SET platform_id = COALESCE(platform_id, :platform_id), "
                "node_id = COALESCE(node_id, 'node_default') WHERE asset_type = :asset_type"
            ),
            {"platform_id": platform_id, "asset_type": asset_type},
        )


def downgrade() -> None:
    pass
