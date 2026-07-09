from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from aiops_common.license import LicenseClaims, LicenseState

from center.backend.app.models import AIAnalysisRecord, ActionRun, ApprovalRequest, Asset, CollectionRun, Incident, SystemAuditLog


def build_center_dashboard(
    session: Session,
    license_state: LicenseState,
    claims: LicenseClaims | None,
    last_heartbeat_at: datetime | None,
) -> dict[str, Any]:
    asset_total = _count(session, Asset)
    collection_total = _count(session, CollectionRun)
    collection_failed = _count_where(session, CollectionRun, CollectionRun.status != "success")
    collection_success = max(0, collection_total - collection_failed)
    incident_total = _count(session, Incident)
    pending_approvals = _count_where(session, ApprovalRequest, ApprovalRequest.status == "pending")
    action_total = _count(session, ActionRun)
    successful_actions = _count_where(session, ActionRun, ActionRun.status == "success")
    verified_actions = _count_where(session, ActionRun, ActionRun.exit_code.is_not(None))
    audit_events = _count(session, SystemAuditLog)

    return {
        "license": {
            "status": license_state.status,
            "reason": license_state.reason,
            "license_id": claims.license_id if claims else None,
            "installation_id": claims.installation_id if claims else None,
            "max_assets": claims.max_assets if claims else None,
            "enabled_features": claims.enabled_features if claims else [],
            "allowed_modes": claims.allowed_modes if claims else [],
            "last_heartbeat_at": _iso(last_heartbeat_at),
        },
        "asset_summary": {
            "total": asset_total,
            "limit": claims.max_assets if claims else None,
            "by_type": _count_by(session, Asset.asset_type),
            "by_health": _count_by(session, Asset.health_status),
        },
        "collection_summary": {
            "total_runs": collection_total,
            "success_runs": collection_success,
            "failed_runs": collection_failed,
            "health_percent": _percent(collection_success, collection_total, default=100),
        },
        "incident_summary": {
            "total": incident_total,
            "open": _count_where(session, Incident, Incident.status == "open"),
            "by_severity": _count_by(session, Incident.severity),
            "by_status": _count_by(session, Incident.status),
        },
        "approval_summary": {
            "total": _count(session, ApprovalRequest),
            "pending": pending_approvals,
            "by_status": _count_by(session, ApprovalRequest.status),
        },
        "action_summary": {
            "total": action_total,
            "success": successful_actions,
            "failed": _count_where(session, ActionRun, ActionRun.status != "success"),
            "success_rate": _percent(successful_actions, action_total),
        },
        "loop_summary": {
            "collection_runs": collection_total,
            "detected_incidents": incident_total,
            "ai_analyses": _count(session, AIAnalysisRecord),
            "pending_approvals": pending_approvals,
            "executed_actions": action_total,
            "verified_actions": verified_actions,
            "audit_events": audit_events,
        },
        "recent_items": _recent_items(session),
    }


def _recent_items(session: Session) -> list[dict[str, Any]]:
    incidents = list(session.scalars(select(Incident)))
    incidents.sort(key=lambda item: (-_severity_rank(item.severity), item.incident_id))
    analyses_by_incident = _latest_analysis_by_incident(session)
    approvals_by_incident = _latest_approval_by_incident(session)
    actions_by_approval = _latest_action_by_approval(session)

    return [
        _recent_incident_item(
            incident,
            analyses_by_incident.get(incident.incident_id),
            approvals_by_incident.get(incident.incident_id),
            actions_by_approval,
        )
        for incident in incidents[:8]
    ]


def _recent_incident_item(
    incident: Incident,
    analysis: AIAnalysisRecord | None,
    approval: ApprovalRequest | None,
    actions_by_approval: dict[str, ActionRun],
) -> dict[str, Any]:
    action_run = actions_by_approval.get(approval.approval_request_id) if approval else None
    verification_result = action_run.verification_result if action_run and isinstance(action_run.verification_result, dict) else {}
    return {
            "type": "incident",
            "id": incident.incident_id,
            "title": incident.title,
            "severity": incident.severity,
            "status": incident.status,
            "asset_ids": incident.asset_ids or [],
            "ai_summary": _analysis_summary(analysis),
            "approval_request_id": approval.approval_request_id if approval else None,
            "approval_status": approval.status if approval else None,
            "playbook_id": approval.playbook_id if approval else None,
            "action_run_id": action_run.action_run_id if action_run else None,
            "action_status": action_run.status if action_run else None,
            "verification_status": verification_result.get("status"),
            "verification_summary": verification_result.get("summary"),
    }


def _latest_analysis_by_incident(session: Session) -> dict[str, AIAnalysisRecord]:
    result: dict[str, AIAnalysisRecord] = {}
    records = session.scalars(select(AIAnalysisRecord).order_by(AIAnalysisRecord.created_at.desc(), AIAnalysisRecord.analysis_id.desc()))
    for record in records:
        result.setdefault(record.incident_id, record)
    return result


def _latest_approval_by_incident(session: Session) -> dict[str, ApprovalRequest]:
    result: dict[str, ApprovalRequest] = {}
    records = session.scalars(select(ApprovalRequest).order_by(ApprovalRequest.approval_request_id.desc()))
    for record in records:
        result.setdefault(record.incident_id, record)
    return result


def _latest_action_by_approval(session: Session) -> dict[str, ActionRun]:
    result: dict[str, ActionRun] = {}
    records = session.scalars(select(ActionRun).order_by(ActionRun.action_run_id.desc()))
    for record in records:
        result.setdefault(record.approval_request_id, record)
    return result


def _analysis_summary(analysis: AIAnalysisRecord | None) -> str | None:
    if analysis is None or not isinstance(analysis.response_payload, dict):
        return None
    summary = analysis.response_payload.get("summary")
    return str(summary) if summary is not None else None


def _count(session: Session, model: Any) -> int:
    return int(session.scalar(select(func.count()).select_from(model)) or 0)


def _count_where(session: Session, model: Any, predicate: Any) -> int:
    return int(session.scalar(select(func.count()).select_from(model).where(predicate)) or 0)


def _count_by(session: Session, column: Any) -> dict[str, int]:
    rows = session.execute(select(column, func.count()).group_by(column).order_by(column)).all()
    return {str(value or "unknown"): int(count) for value, count in rows}


def _percent(part: int, total: int, default: int = 0) -> int:
    if total == 0:
        return default
    return round(part / total * 100)


def _severity_rank(severity: str) -> int:
    return {"critical": 4, "high": 3, "medium": 2, "low": 1}.get(severity, 0)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None
