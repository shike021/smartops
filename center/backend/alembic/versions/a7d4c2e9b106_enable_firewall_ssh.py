"""enable SSH credential bindings for the builtin firewall platform

Revision ID: a7d4c2e9b106
Revises: f9c2e7b4a105
Create Date: 2026-08-31 14:30:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a7d4c2e9b106"
down_revision: Union[str, Sequence[str], None] = "f9c2e7b4a105"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _firewall_platform() -> sa.TableClause:
    return sa.table(
        "asset_platforms",
        sa.column("platform_id", sa.String),
        sa.column("protocols", sa.JSON),
    )


def _set_ssh_enabled(enabled: bool) -> None:
    bind = op.get_bind()
    platforms = _firewall_platform()
    protocols = bind.execute(
        sa.select(platforms.c.protocols).where(platforms.c.platform_id == "firewall")
    ).scalar_one_or_none()
    if protocols is None:
        return

    normalized = [str(protocol).strip().upper() for protocol in protocols if str(protocol).strip()]
    if enabled:
        if "SSH" not in normalized:
            normalized.append("SSH")
    else:
        normalized = [protocol for protocol in normalized if protocol != "SSH"]
    bind.execute(
        sa.update(platforms)
        .where(platforms.c.platform_id == "firewall")
        .values(protocols=normalized)
    )


def upgrade() -> None:
    _set_ssh_enabled(True)


def downgrade() -> None:
    _set_ssh_enabled(False)
