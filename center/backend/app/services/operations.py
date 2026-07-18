from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime, timezone
import io

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from center.backend.app.models import SystemAuditLog
from center.backend.app.services.audit import audit_log_to_dict


@dataclass(frozen=True)
class OperationFilters:
    start: datetime | None = None
    end: datetime | None = None
    actor: str | None = None
    object: str | None = None
    source: str | None = None
    action: str | None = None
    result: str | None = None


class OperationRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def list(self, filters: OperationFilters, page: int, page_size: int) -> tuple[list[SystemAuditLog], int]:
        statement = _apply_filters(select(SystemAuditLog), filters)
        count_statement = _apply_filters(select(func.count()).select_from(SystemAuditLog), filters)
        total = int(self.session.scalar(count_statement) or 0)
        items = list(
            self.session.scalars(
                statement.order_by(SystemAuditLog.created_at.desc(), SystemAuditLog.audit_id.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        )
        return items, total

    def all(self, filters: OperationFilters) -> list[SystemAuditLog]:
        return list(
            self.session.scalars(
                _apply_filters(select(SystemAuditLog), filters).order_by(
                    SystemAuditLog.created_at.desc(), SystemAuditLog.audit_id.desc()
                )
            )
        )

    def get(self, audit_id: int) -> SystemAuditLog | None:
        return self.session.get(SystemAuditLog, audit_id)


def operations_csv(records: list[SystemAuditLog]) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    fields = (
        "audit_id",
        "created_at",
        "actor_id",
        "actor_name",
        "actor_role",
        "source",
        "request_id",
        "action",
        "object_type",
        "object_id",
        "result",
        "risk_level",
        "source_ip",
        "summary",
        "event_type",
    )
    writer.writerow(fields)
    for record in records:
        item = audit_log_to_dict(record)
        writer.writerow([_spreadsheet_safe(item.get(field)) for field in fields])
    return ("\ufeff" + output.getvalue()).encode("utf-8")


def _apply_filters(statement, filters: OperationFilters):
    if filters.start is not None:
        statement = statement.where(SystemAuditLog.created_at >= _naive_utc(filters.start))
    if filters.end is not None:
        statement = statement.where(SystemAuditLog.created_at < _naive_utc(filters.end))
    if filters.actor:
        pattern = f"%{filters.actor}%"
        statement = statement.where(
            or_(SystemAuditLog.actor_name.ilike(pattern), SystemAuditLog.actor_id.ilike(pattern))
        )
    if filters.object:
        pattern = f"%{filters.object}%"
        statement = statement.where(
            or_(SystemAuditLog.object_type.ilike(pattern), SystemAuditLog.object_id.ilike(pattern))
        )
    if filters.source:
        statement = statement.where(SystemAuditLog.source == filters.source)
    if filters.action:
        statement = statement.where(SystemAuditLog.action == filters.action)
    if filters.result:
        statement = statement.where(SystemAuditLog.result == filters.result)
    return statement


def _naive_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def _spreadsheet_safe(value: object) -> str:
    text = "" if value is None else str(value)
    if text.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + text
    return text
