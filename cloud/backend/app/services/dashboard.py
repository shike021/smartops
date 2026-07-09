from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from cloud.backend.app.models import CloudAuditLog, Installation, InstallationHeartbeat, License


def build_cloud_dashboard(session: Session) -> dict[str, Any]:
    license_count = _count(session, License)
    installation_count = _count(session, Installation)
    active_installation_count = _count_where(session, Installation, Installation.heartbeat_status == "active")
    heartbeat_count = _count(session, InstallationHeartbeat)
    used_assets = int(session.scalar(select(func.coalesce(func.sum(Installation.asset_count), 0))) or 0)
    max_assets = int(session.scalar(select(func.coalesce(func.sum(License.max_assets), 0))) or 0)

    return {
        "license_count": license_count,
        "installation_count": installation_count,
        "active_installation_count": active_installation_count,
        "heartbeat_count": heartbeat_count,
        "license_summary": {
            "total": license_count,
            "by_status": _count_by(session, License.status),
            "total_asset_limit": max_assets,
        },
        "installation_summary": {
            "total": installation_count,
            "active": active_installation_count,
            "by_version": _count_by(session, Installation.center_version),
            "by_license_status": _count_by(session, Installation.license_status),
        },
        "heartbeat_summary": {
            "total": heartbeat_count,
            "active": active_installation_count,
            "late": _count_where(session, Installation, Installation.heartbeat_status != "active"),
            "by_status": _count_by(session, Installation.heartbeat_status),
        },
        "asset_usage_summary": {
            "used_assets": used_assets,
            "max_assets": max_assets,
            "usage_percent": _percent(used_assets, max_assets),
        },
        "recent_audit_items": _recent_audit_items(session),
    }


def _recent_audit_items(session: Session) -> list[dict[str, Any]]:
    rows = session.scalars(select(CloudAuditLog).order_by(CloudAuditLog.audit_id.desc()).limit(10))
    return [
        {
            "audit_id": item.audit_id,
            "event_type": item.event_type,
            "payload": item.payload or {},
            "created_at": _iso(item.created_at),
        }
        for item in rows
    ]


def _count(session: Session, model: Any) -> int:
    return int(session.scalar(select(func.count()).select_from(model)) or 0)


def _count_where(session: Session, model: Any, predicate: Any) -> int:
    return int(session.scalar(select(func.count()).select_from(model).where(predicate)) or 0)


def _count_by(session: Session, column: Any) -> dict[str, int]:
    rows = session.execute(select(column, func.count()).group_by(column).order_by(column)).all()
    return {str(value or "unknown"): int(count) for value, count in rows}


def _percent(part: int, total: int) -> int:
    if total == 0:
        return 0
    return round(part / total * 100)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None
