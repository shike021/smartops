from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from center.backend.app.models import ActionRun, Asset, CollectionRun, Incident, SystemAuditLog, WeeklyReport
from center.backend.app.report.generator import build_weekly_report_markdown


class WeeklyReportRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def list(self) -> list[WeeklyReport]:
        return list(self.session.scalars(select(WeeklyReport).order_by(WeeklyReport.week_start.desc(), WeeklyReport.report_id)))

    def generate(self, now: datetime | None = None) -> WeeklyReport:
        generated_at = now or datetime.utcnow()
        stats = self._stats()
        report = WeeklyReport(
            report_id=self._next_report_id(),
            week_start=_week_start(generated_at),
            health_score=_health_score(stats),
            content_markdown=build_weekly_report_markdown(stats),
        )
        self.session.add(report)
        self.session.add(
            SystemAuditLog(
                event_type="weekly_report_generated",
                payload={
                    "report_id": report.report_id,
                    "health_score": report.health_score,
                    "stats": stats,
                },
            )
        )
        self.session.commit()
        self.session.refresh(report)
        return report

    def _stats(self) -> dict[str, int]:
        return {
            "assets": _count(self.session, Asset),
            "incidents": _count(self.session, Incident),
            "action_runs": _count(self.session, ActionRun),
            "collection_runs": _count(self.session, CollectionRun),
            "failed_action_runs": _count_where(self.session, ActionRun, ActionRun.status != "success"),
            "failed_collection_runs": _count_where(self.session, CollectionRun, CollectionRun.status != "success"),
        }

    def _next_report_id(self) -> str:
        count = int(self.session.scalar(select(func.count()).select_from(WeeklyReport)) or 0)
        return f"weekly_{count + 1:06d}"


def weekly_report_to_dict(report: WeeklyReport) -> dict[str, Any]:
    return {
        "report_id": report.report_id,
        "week_start": report.week_start.isoformat(),
        "health_score": report.health_score,
        "content_markdown": report.content_markdown,
    }


def _health_score(stats: dict[str, int]) -> int:
    penalty = stats["incidents"] * 10 + stats["failed_action_runs"] * 10 + stats["failed_collection_runs"] * 5
    return max(0, min(100, 100 - penalty))


def _week_start(value: datetime) -> datetime:
    start = value - timedelta(days=value.weekday())
    return start.replace(hour=0, minute=0, second=0, microsecond=0)


def _count(session: Session, model: Any) -> int:
    return int(session.scalar(select(func.count()).select_from(model)) or 0)


def _count_where(session: Session, model: Any, predicate: Any) -> int:
    return int(session.scalar(select(func.count()).select_from(model).where(predicate)) or 0)
