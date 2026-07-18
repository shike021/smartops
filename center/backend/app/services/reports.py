from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from center.backend.app.models import Incident, SystemAuditLog, WeeklyReport
from center.backend.app.report.generator import build_weekly_report_markdown, render_safe_report_html
from center.backend.app.services.audit import record_audit
from center.backend.app.services.smtp_notifications import enqueue_policy_email


SHANGHAI = ZoneInfo("Asia/Shanghai")
WeeklyReportEmailEnqueuer = Callable[[str], None]


class WeeklyReportRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def list(self) -> list[WeeklyReport]:
        return list(self.session.scalars(select(WeeklyReport).order_by(WeeklyReport.week_start.desc(), WeeklyReport.report_id)))

    def get(self, report_id: str) -> WeeklyReport | None:
        return self.session.get(WeeklyReport, report_id)

    def generate(
        self,
        now: datetime | None = None,
        *,
        target_date: date | datetime | None = None,
        source: str = "manual",
    ) -> WeeklyReport:
        target = target_date or now or datetime.now(SHANGHAI)
        local_start, local_end, utc_start, utc_end = shanghai_natural_week(target)
        stats = self._stats(local_start, local_end, utc_start, utc_end)
        health_score = 0
        markdown = build_weekly_report_markdown(stats)
        generated_at = datetime.utcnow()
        report = WeeklyReport(
            report_id=f"weekly_{uuid4().hex}",
            week_start=local_start,
            week_end=local_end,
            health_score=health_score,
            content_markdown=markdown,
            content_html=render_safe_report_html(markdown),
            stats=stats,
            generation_status="completed",
            generation_source=source,
            created_at=generated_at,
            updated_at=generated_at,
        )
        self.session.add(report)
        record_audit(
            self.session,
            "weekly_report_generated",
            {"report_id": report.report_id, "health_score": report.health_score, "week_start": local_start.date().isoformat()},
            source="scheduler" if source == "scheduler" else None,
            action="weekly_report.generate",
            object_type="weekly_report",
            object_id=report.report_id,
            result="success",
            summary=f"生成周报：{local_start.date().isoformat()} 至 {local_end.date().isoformat()}",
        )
        enqueue_policy_email(
            self.session,
            "weekly_report",
            f"SmartOps 运维周报：{stats['week_label']}",
            markdown,
            body_html=report.content_html,
            idempotency_key=f"weekly_report:{report.report_id}",
        )
        self.session.commit()
        self.session.refresh(report)
        return report

    def scheduled_for_week(self, target_date: date | datetime) -> WeeklyReport | None:
        local_start, _, _, _ = shanghai_natural_week(target_date)
        return self.session.scalar(
            select(WeeklyReport).where(
                WeeklyReport.week_start == local_start,
                WeeklyReport.generation_source == "scheduler",
            )
        )

    def _stats(
        self,
        local_start: datetime,
        local_end: datetime,
        utc_start: datetime,
        utc_end: datetime,
    ) -> dict[str, Any]:
        problems_found = int(
            self.session.scalar(
                select(func.count()).select_from(Incident).where(
                    Incident.created_at >= utc_start, Incident.created_at < utc_end
                )
            )
            or 0
        )
        problems_handled = int(
            self.session.scalar(
                select(func.count()).select_from(Incident).where(
                    Incident.resolved_at >= utc_start, Incident.resolved_at < utc_end
                )
            )
            or 0
        )
        operations = list(
            self.session.scalars(
                select(SystemAuditLog)
                .where(
                    SystemAuditLog.created_at >= utc_start,
                    SystemAuditLog.created_at < utc_end,
                    SystemAuditLog.actor_role.is_not(None),
                    SystemAuditLog.source.in_(("api", "console", "im")),
                )
                .order_by(SystemAuditLog.created_at, SystemAuditLog.audit_id)
            )
        )
        manual_operations = [
            {
                "created_at": operation.created_at.isoformat(),
                "actor_name": operation.actor_name or "未知用户",
                "action": operation.action or operation.event_type,
                "object_type": operation.object_type,
                "object_id": operation.object_id,
                "result": operation.result or "neutral",
                "summary": operation.summary or operation.event_type,
            }
            for operation in operations
        ]
        return {
            "week_label": f"{local_start.date().isoformat()} 至 {local_end.date().isoformat()}",
            "problems_found": problems_found,
            "problems_handled": problems_handled,
            "manual_operations_count": len(manual_operations),
            "manual_operations": manual_operations,
            "has_data": bool(problems_found or problems_handled or manual_operations),
        }


def generate_scheduled_weekly_report(
    session: Session,
    *,
    target_date: date | datetime,
    email_enqueuer: WeeklyReportEmailEnqueuer | None = None,
) -> WeeklyReport:
    repository = WeeklyReportRepository(session)
    existing = repository.scheduled_for_week(target_date)
    if existing is not None:
        return existing
    try:
        report = repository.generate(target_date=target_date, source="scheduler")
    except IntegrityError:
        session.rollback()
        report = repository.scheduled_for_week(target_date)
        if report is None:
            raise
        return report
    if email_enqueuer is not None:
        email_enqueuer(report.report_id)
    return report


def weekly_report_to_dict(report: WeeklyReport) -> dict[str, Any]:
    week_end = report.week_end or (report.week_start + timedelta(days=6, hours=23, minutes=59, seconds=59, microseconds=999999))
    return {
        "report_id": report.report_id,
        "week_start": report.week_start.isoformat(),
        "week_end": week_end.isoformat(),
        "health_score": report.health_score,
        "content_markdown": report.content_markdown,
        "content_html": report.content_html or render_safe_report_html(report.content_markdown),
        "stats": report.stats or {},
        "generation_status": report.generation_status or "completed",
        "generation_source": report.generation_source or "legacy",
        "created_at": report.created_at.isoformat() if report.created_at else report.week_start.isoformat(),
        "updated_at": report.updated_at.isoformat() if report.updated_at else report.week_start.isoformat(),
    }


def shanghai_natural_week(value: date | datetime) -> tuple[datetime, datetime, datetime, datetime]:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            local_date = value.date()
        else:
            local_date = value.astimezone(SHANGHAI).date()
    else:
        local_date = value
    monday = local_date - timedelta(days=local_date.weekday())
    next_monday = monday + timedelta(days=7)
    local_start_aware = datetime.combine(monday, time.min, SHANGHAI)
    local_end_aware = datetime.combine(next_monday, time.min, SHANGHAI) - timedelta(microseconds=1)
    utc_start = local_start_aware.astimezone(timezone.utc).replace(tzinfo=None)
    utc_end = datetime.combine(next_monday, time.min, SHANGHAI).astimezone(timezone.utc).replace(tzinfo=None)
    return local_start_aware.replace(tzinfo=None), local_end_aware.replace(tzinfo=None), utc_start, utc_end
