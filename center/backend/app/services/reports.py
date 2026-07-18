from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from center.backend.app.models import ActionRun, ApprovalRequest, Asset, CollectionRun, Incident, WeeklyReport
from center.backend.app.report.generator import build_weekly_report_markdown, render_safe_report_html
from center.backend.app.services.audit import record_audit, sanitize_audit_payload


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
        health_score = _health_score(stats)
        stats["health_score"] = health_score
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
        collection_time = func.coalesce(CollectionRun.started_at, CollectionRun.created_at)
        action_time = func.coalesce(ActionRun.started_at, ActionRun.created_at)
        collection_runs = list(
            self.session.scalars(select(CollectionRun).where(collection_time >= utc_start, collection_time < utc_end))
        )
        actions = list(self.session.scalars(select(ActionRun).where(action_time >= utc_start, action_time < utc_end)))
        opened = list(
            self.session.scalars(select(Incident).where(Incident.created_at >= utc_start, Incident.created_at < utc_end))
        )
        resolved_count = int(
            self.session.scalar(
                select(func.count()).select_from(Incident).where(
                    Incident.resolved_at >= utc_start, Incident.resolved_at < utc_end
                )
            )
            or 0
        )
        approvals = list(
            self.session.scalars(
                select(ApprovalRequest).where(
                    ApprovalRequest.created_at >= utc_start, ApprovalRequest.created_at < utc_end
                )
            )
        )
        assets = int(
            self.session.scalar(
                select(func.count()).select_from(Asset).where(Asset.created_at >= utc_start, Asset.created_at < utc_end)
            )
            or 0
        )

        inspection_total = sum(run.total_assets or 0 for run in collection_runs)
        inspection_success = sum(run.success_assets or 0 for run in collection_runs)
        inspection_rate = round(inspection_success * 100 / inspection_total, 2) if inspection_total else None
        decision_seconds = [
            int((approval.decided_at - approval.created_at).total_seconds())
            for approval in approvals
            if approval.decided_at is not None and approval.created_at is not None and approval.decided_at >= approval.created_at
        ]
        reasons: Counter[str] = Counter()
        for run in collection_runs:
            if run.status != "success":
                reason = str(sanitize_audit_payload(run.error_summary or "巡检失败，未提供原因"))[:160]
                reasons[reason] += 1
        for action in actions:
            if action.status != "success":
                reason = f"执行退出码 {action.exit_code}" if action.exit_code is not None else "执行失败，未提供退出码"
                reasons[reason] += 1

        stats: dict[str, Any] = {
            "week_label": f"{local_start.date().isoformat()} 至 {local_end.date().isoformat()}",
            "inspection_total_assets": inspection_total,
            "inspection_success_assets": inspection_success,
            "inspection_success_rate": inspection_rate,
            "incidents_opened": len(opened),
            "incidents_resolved": resolved_count,
            "approvals": len(approvals),
            "approval_average_decision_seconds": round(sum(decision_seconds) / len(decision_seconds)) if decision_seconds else None,
            "actions_total": len(actions),
            "actions_successful": sum(action.status == "success" for action in actions),
            "actions_verified": sum((action.verification_result or {}).get("status") == "success" for action in actions),
            "failure_reasons": dict(reasons),
            "assets": assets,
            "incidents": len(opened),
            "action_runs": len(actions),
            "collection_runs": len(collection_runs),
            "failed_action_runs": sum(action.status != "success" for action in actions),
            "failed_collection_runs": sum(run.status != "success" for run in collection_runs),
        }
        stats["has_data"] = any(
            stats[key]
            for key in ("inspection_total_assets", "incidents_opened", "incidents_resolved", "approvals", "actions_total", "assets")
        )
        return stats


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


def _health_score(stats: dict[str, Any]) -> int:
    if not stats["has_data"]:
        return 0
    penalty = stats["incidents_opened"] * 10 + stats["failed_action_runs"] * 10 + stats["failed_collection_runs"] * 5
    return max(0, min(100, 100 - penalty))
