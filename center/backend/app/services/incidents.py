from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from aiops_common.rules import Incident as RuleIncident
from aiops_common.rules import LogEvent, RuleEngine, default_rules

from center.backend.app.models import AIAnalysisRecord, ActionRun, ApprovalRequest, Incident, SystemAuditLog
from center.backend.app.schemas import ApprovalRequestCreate


def build_incidents_from_log_events(events: list[LogEvent]) -> list[RuleIncident]:
    return RuleEngine(default_rules()).evaluate(events)


class IncidentRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def list(self) -> list[Incident]:
        return list(self.session.scalars(select(Incident).order_by(Incident.incident_id)))

    def get(self, incident_id: str) -> Incident | None:
        return self.session.get(Incident, incident_id)

    def get_or_create_manual(self, incident_id: str) -> Incident:
        incident = self.get(incident_id)
        if incident is not None:
            return incident
        incident = Incident(
            incident_id=incident_id,
            title="Manual incident",
            severity="medium",
            status="open",
            asset_ids=[],
            evidence={"items": []},
        )
        self.session.add(incident)
        return incident

    def create_mock_analysis(self, incident_id: str, data_policy: str) -> dict[str, Any]:
        self.get_or_create_manual(incident_id)
        analysis = {
            "incident_id": incident_id,
            "summary": "AI provider adapter is configured; mock analysis recorded for contract skeleton.",
            "severity": "medium",
            "confidence": 0.5,
            "possible_causes": ["insufficient integrated telemetry in skeleton"],
            "evidence": [],
            "suggested_actions": ["review incident evidence"],
            "recommended_playbooks": [],
            "need_human_approval": False,
            "data_policy": data_policy,
            "created_at": datetime.utcnow().isoformat(),
        }
        self.session.add(
            AIAnalysisRecord(
                analysis_id=self._next_analysis_id(),
                incident_id=incident_id,
                data_policy=data_policy,
                request_audit={"data_policy": data_policy},
                response_payload=analysis,
            )
        )
        record_audit(self.session, "ai_analysis_created", {"incident_id": incident_id, "data_policy": data_policy})
        self.session.commit()
        return analysis

    def _next_analysis_id(self) -> str:
        count = int(self.session.scalar(select(func.count()).select_from(AIAnalysisRecord)) or 0)
        return f"analysis_{count + 1:06d}"


class ApprovalRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def list(self) -> list[ApprovalRequest]:
        return list(self.session.scalars(select(ApprovalRequest).order_by(ApprovalRequest.approval_request_id)))

    def get(self, approval_request_id: str) -> ApprovalRequest | None:
        return self.session.get(ApprovalRequest, approval_request_id)

    def next_approval_id(self) -> str:
        count = int(self.session.scalar(select(func.count()).select_from(ApprovalRequest)) or 0)
        return f"apr_{count + 1:06d}"

    def create(self, approval_request_id: str, incident_id: str, payload: ApprovalRequestCreate) -> ApprovalRequest:
        approval = ApprovalRequest(
            approval_request_id=approval_request_id,
            incident_id=incident_id,
            playbook_id=payload.playbook_id,
            risk_level=payload.risk_level,
            status="pending",
            channel_id=payload.channel_id,
            approval_group=payload.approval_group,
        )
        self.session.add(approval)
        record_audit(self.session, "approval_requested", {"approval_request_id": approval_request_id, "incident_id": incident_id})
        self.session.commit()
        self.session.refresh(approval)
        return approval

    def set_status(self, approval_request_id: str, status: str) -> ApprovalRequest | None:
        approval = self.get(approval_request_id)
        if approval is None:
            return None
        approval.status = status
        record_audit(self.session, "approval_status_changed", {"approval_request_id": approval_request_id, "status": status})
        self.session.commit()
        self.session.refresh(approval)
        return approval

    def decide_public_approval(
        self,
        approval_request_id: str,
        action: str,
        audit_identity: dict[str, Any],
    ) -> tuple[ApprovalRequest, ActionRun] | None:
        approval = self.get(approval_request_id)
        if approval is None:
            return None
        approval.status = "approved" if action == "approve" else "rejected"
        action_run = ActionRun(
            action_run_id=self._next_action_id(),
            approval_request_id=approval_request_id,
            status="queued" if action == "approve" else "cancelled",
            stdout=None,
            stderr=None,
            exit_code=None,
        )
        self.session.add(action_run)
        record_audit(
            self.session,
            "public_approval_decided",
            {"approval_request_id": approval_request_id, "action": action, **audit_identity},
        )
        self.session.commit()
        self.session.refresh(approval)
        self.session.refresh(action_run)
        return approval, action_run

    def list_action_runs(self) -> list[ActionRun]:
        return list(self.session.scalars(select(ActionRun).order_by(ActionRun.action_run_id)))

    def _next_action_id(self) -> str:
        count = int(self.session.scalar(select(func.count()).select_from(ActionRun)) or 0)
        return f"act_{count + 1:06d}"


def incident_to_dict(incident: Incident) -> dict[str, Any]:
    return {
        "incident_id": incident.incident_id,
        "title": incident.title,
        "severity": incident.severity,
        "status": incident.status,
        "asset_ids": incident.asset_ids or [],
        "evidence": _evidence_items(incident.evidence),
    }


def approval_to_dict(approval: ApprovalRequest, public_approval_token: str | None = None) -> dict[str, Any]:
    result: dict[str, Any] = {
        "approval_request_id": approval.approval_request_id,
        "incident_id": approval.incident_id,
        "playbook_id": approval.playbook_id,
        "risk_level": approval.risk_level,
        "status": approval.status,
        "channel_id": approval.channel_id,
        "approval_group": approval.approval_group,
    }
    if public_approval_token is not None:
        result["public_approval_token"] = public_approval_token
    return result


def action_run_to_dict(action_run: ActionRun) -> dict[str, Any]:
    return {
        "action_run_id": action_run.action_run_id,
        "approval_request_id": action_run.approval_request_id,
        "status": action_run.status,
        "stdout": action_run.stdout,
        "stderr": action_run.stderr,
        "exit_code": action_run.exit_code,
    }


def record_audit(session: Session, event_type: str, payload: dict[str, Any]) -> None:
    session.add(SystemAuditLog(event_type=event_type, payload=payload))


def _evidence_items(evidence: Any) -> Any:
    if isinstance(evidence, dict) and "items" in evidence:
        return evidence["items"]
    return evidence or []
