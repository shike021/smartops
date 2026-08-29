from __future__ import annotations

from dataclasses import asdict
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from aiops_common.ai_context import AIDataPolicy, build_incident_context
from aiops_common.rules import Incident as RuleIncident
from aiops_common.rules import LogEvent as RuleLogEvent
from aiops_common.rules import RuleEngine, default_rules

from center.backend.app.analyzer.provider import AIAnalysisProvider
from center.backend.app.models import AIAnalysisRecord, ActionRun, ApprovalRequest, Incident, LogEvent
from center.backend.app.schemas import ApprovalRequestCreate
from center.backend.app.services.audit import record_audit as record_structured_audit
from center.backend.app.services.smtp_notifications import enqueue_policy_email


def build_incidents_from_log_events(events: list[RuleLogEvent]) -> list[RuleIncident]:
    return RuleEngine(default_rules()).evaluate(events)


class IncidentRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def list(self) -> list[Incident]:
        return list(self.session.scalars(select(Incident).order_by(Incident.incident_id)))

    def get(self, incident_id: str) -> Incident | None:
        return self.session.get(Incident, incident_id)

    def latest_analysis(self, incident_id: str) -> AIAnalysisRecord | None:
        return self.session.scalar(
            select(AIAnalysisRecord)
            .where(AIAnalysisRecord.incident_id == incident_id)
            .order_by(AIAnalysisRecord.created_at.desc(), AIAnalysisRecord.analysis_id.desc())
            .limit(1)
        )

    def latest_final_analysis(self, incident: Incident) -> AIAnalysisRecord | None:
        """Newest final analysis for the incident's current evidence revision.

        Intermediate, stale, and blocked diagnosis records are never eligible.
        Legacy analyses created before provenance tracking carry a NULL
        ``evidence_revision`` and remain usable in ``off``/``shadow``.
        """
        record = self.session.scalar(
            select(AIAnalysisRecord)
            .where(
                AIAnalysisRecord.incident_id == incident.incident_id,
                AIAnalysisRecord.is_final.is_(True),
                AIAnalysisRecord.evidence_revision == incident.evidence_revision,
            )
            .order_by(AIAnalysisRecord.created_at.desc(), AIAnalysisRecord.analysis_id.desc())
            .limit(1)
        )
        if record is not None:
            return record
        has_provenance = self.session.scalar(
            select(AIAnalysisRecord)
            .where(
                AIAnalysisRecord.incident_id == incident.incident_id,
                AIAnalysisRecord.evidence_revision.is_not(None),
            )
            .limit(1)
        )
        if has_provenance is None:
            return self.latest_analysis(incident.incident_id)
        return None

    def latest_analyses_by_incident(self) -> dict[str, AIAnalysisRecord]:
        analyses: dict[str, AIAnalysisRecord] = {}
        incidents = {item.incident_id: item for item in self.list()}
        records = self.session.scalars(
            select(AIAnalysisRecord).order_by(AIAnalysisRecord.created_at.desc(), AIAnalysisRecord.analysis_id.desc())
        )
        seen: set[str] = set()
        for record in records:
            if record.incident_id in seen:
                continue
            if record.evidence_revision is not None:
                incident = incidents.get(record.incident_id)
                if (
                    incident is None
                    or not record.is_final
                    or record.evidence_revision != incident.evidence_revision
                ):
                    continue
            analyses[record.incident_id] = record
            seen.add(record.incident_id)
        return analyses

    def ensure_approval_is_actionable(self, incident_id: str, playbook_id: str) -> None:
        incident = self.get(incident_id)
        if incident is None:
            raise ApprovalEligibilityError("事件不存在。")
        analysis = self.latest_final_analysis(incident)
        if analysis is None:
            raise ApprovalEligibilityError("请先完成 AI 分析；当前事件没有可审批的处理建议。")
        payload = analysis.response_payload if isinstance(analysis.response_payload, dict) else {}
        if not analysis_requires_approval(payload):
            raise ApprovalEligibilityError("该事件最新 AI 分析显示无需审批，不能创建审批请求。")
        if playbook_id not in recommended_playbook_ids(payload):
            raise ApprovalEligibilityError("所选 Playbook 不在最新 AI 分析的推荐执行项中。")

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
        self.session.flush()
        return incident

    def create_analysis(self, incident_id: str, data_policy: str, provider: AIAnalysisProvider) -> dict[str, Any]:
        incident = self.get_or_create_manual(incident_id)
        events = self._events_for_incident(incident)
        context, outbound_audit = build_incident_context(
            incident_id=incident.incident_id,
            title=incident.title,
            asset_ids=incident.asset_ids or [],
            events=events,
            policy=AIDataPolicy(data_policy),
        )
        provider_response = provider.analyze(context)
        analysis = {
            "incident_id": incident_id,
            **provider_response,
            "data_policy": data_policy,
            "created_at": datetime.utcnow().isoformat(),
        }
        analysis["approval_required"] = analysis_requires_approval(analysis)
        request_audit = {**asdict(outbound_audit), **provider.audit_metadata()}
        self.session.add(
            AIAnalysisRecord(
                analysis_id=self._next_analysis_id(),
                incident_id=incident_id,
                data_policy=data_policy,
                request_audit=request_audit,
                response_payload=analysis,
            )
        )
        record_audit(
            self.session,
            "ai_analysis_created",
            {
                "incident_id": incident_id,
                "data_policy": data_policy,
                "sent_raw_event_count": outbound_audit.sent_raw_event_count,
                "provider": request_audit.get("provider"),
            },
        )
        self.session.commit()
        return analysis

    def _events_for_incident(self, incident: Incident) -> list[RuleLogEvent]:
        evidence = incident.evidence if isinstance(incident.evidence, dict) else {}
        event_ids = evidence.get("event_ids") or []
        if not event_ids:
            return []

        records = self.session.scalars(select(LogEvent).where(LogEvent.event_id.in_(event_ids)).order_by(LogEvent.timestamp)).all()
        return [
            RuleLogEvent(
                event_id=record.event_id,
                asset_id=record.asset_id,
                source_type=record.source_type,
                timestamp=record.timestamp,
                severity=record.severity,
                message=record.message,
            )
            for record in records
        ]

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

    def create(
        self,
        approval_request_id: str,
        incident_id: str,
        payload: ApprovalRequestCreate,
        *,
        requested_by_user_id: int | None = None,
        agent_task_id: str | None = None,
    ) -> ApprovalRequest:
        approval = ApprovalRequest(
            approval_request_id=approval_request_id,
            incident_id=incident_id,
            playbook_id=payload.playbook_id,
            capability_id=payload.capability_id,
            risk_level=payload.risk_level,
            status="pending",
            channel_id=payload.channel_id,
            approval_group=payload.approval_group,
            requested_by_user_id=requested_by_user_id,
            agent_task_id=agent_task_id,
            params=payload.params,
            action_snapshot=payload.action_snapshot,
        )
        self.session.add(approval)
        record_audit(self.session, "approval_requested", {"approval_request_id": approval_request_id, "incident_id": incident_id})
        execution_name = payload.capability_id or payload.playbook_id or "受控执行项"
        enqueue_policy_email(
            self.session,
            "pending_approval",
            f"SmartOps 待审批：{execution_name}",
            f"事件 {incident_id} 请求执行 {execution_name}，风险等级 {payload.risk_level}，请登录本地中心处理。",
            idempotency_key=f"pending_approval:{approval_request_id}",
        )
        self.session.commit()
        self.session.refresh(approval)
        return approval

    def set_status(self, approval_request_id: str, status: str) -> ApprovalRequest | None:
        approval = self.get(approval_request_id)
        if approval is None:
            return None
        approval.status = status
        if status in {"approved", "rejected"}:
            approval.decided_at = datetime.utcnow()
        record_audit(self.session, "approval_status_changed", {"approval_request_id": approval_request_id, "status": status})
        self.session.commit()
        self.session.refresh(approval)
        return approval

    def set_status_if_pending(self, approval_request_id: str, status: str) -> tuple[ApprovalRequest, bool]:
        """Compare-and-set a pending approval to ``status``.

        Returns ``(approval, True)`` when the transition was applied, or
        ``(current, False)`` when the approval was already decided so a replay
        never re-executes the action.
        """
        result = self.session.execute(
            update(ApprovalRequest)
            .where(
                ApprovalRequest.approval_request_id == approval_request_id,
                ApprovalRequest.status == "pending",
            )
            .values(
                status=status,
                decided_at=datetime.utcnow(),
                updated_at=datetime.utcnow(),
            )
            .execution_options(synchronize_session=False)
            .returning(ApprovalRequest.approval_request_id)
        )
        if result.scalar_one_or_none() is None:
            self.session.rollback()
            return self.get(approval_request_id), False
        self.session.commit()
        self.session.expire_all()
        approval = self.get(approval_request_id)
        record_audit(self.session, "approval_status_changed", {"approval_request_id": approval_request_id, "status": status})
        self.session.commit()
        return approval, True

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
        approval.decided_at = datetime.utcnow()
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

    def create_action_run(self, approval_request_id: str, status: str = "queued") -> ActionRun:
        action_run = ActionRun(
            action_run_id=self._next_action_id(),
            approval_request_id=approval_request_id,
            status=status,
            stdout=None,
            stderr=None,
            exit_code=None,
        )
        self.session.add(action_run)
        record_audit(
            self.session,
            "action_run_created",
            {"action_run_id": action_run.action_run_id, "approval_request_id": approval_request_id, "status": status},
        )
        self.session.commit()
        self.session.refresh(action_run)
        return action_run

    def complete_action_run(self, action_run_id: str, summary: dict[str, Any]) -> ActionRun | None:
        action_run = self.session.get(ActionRun, action_run_id)
        if action_run is None:
            return None
        steps = list(summary.get("steps") or [])
        action_run.status = str(summary.get("status") or "failed")
        now = datetime.utcnow()
        action_run.started_at = action_run.started_at or action_run.created_at or now
        action_run.ended_at = now
        action_run.stdout = "\n".join(_format_step_output(step, "stdout") for step in steps if isinstance(step, dict))
        action_run.stderr = "\n".join(str(step.get("stderr") or "") for step in steps if isinstance(step, dict))
        action_run.exit_code = 0 if action_run.status == "success" else 1
        action_run.verification_result = _build_verification_result(action_run.status, steps)
        record_audit(
            self.session,
            "action_run_completed",
            {"action_run_id": action_run_id, "status": action_run.status, "step_count": len(steps)},
        )
        status_label = "成功" if action_run.status == "success" else "失败"
        enqueue_policy_email(
            self.session,
            "action_result",
            f"SmartOps 执行{status_label}：{action_run_id}",
            f"执行记录 {action_run_id} 已结束，结果：{status_label}。请登录本地中心查看验证详情。",
            idempotency_key=f"action_result:{action_run_id}:{action_run.status}",
        )
        self.session.commit()
        self.session.refresh(action_run)
        return action_run

    def _next_action_id(self) -> str:
        count = int(self.session.scalar(select(func.count()).select_from(ActionRun)) or 0)
        return f"act_{count + 1:06d}"


class ApprovalEligibilityError(ValueError):
    pass


def incident_to_dict(incident: Incident, latest_analysis: AIAnalysisRecord | None = None) -> dict[str, Any]:
    result: dict[str, Any] = {
        "incident_id": incident.incident_id,
        "title": incident.title,
        "severity": incident.severity,
        "status": incident.status,
        "asset_ids": incident.asset_ids or [],
        "evidence": _evidence_items(incident.evidence),
    }
    if latest_analysis is not None:
        result["latest_analysis"] = analysis_to_dict(latest_analysis)
    return result


def analysis_to_dict(analysis: AIAnalysisRecord) -> dict[str, Any]:
    payload = analysis.response_payload if isinstance(analysis.response_payload, dict) else {}
    return {
        "analysis_id": analysis.analysis_id,
        "summary": str(payload.get("summary") or "暂无 AI 摘要"),
        "severity": str(payload.get("severity") or "unknown"),
        "confidence": payload.get("confidence"),
        "possible_causes": _analysis_items(payload.get("possible_causes")),
        "evidence": _analysis_items(payload.get("evidence")),
        "suggested_actions": _analysis_items(payload.get("suggested_actions")),
        "recommended_playbooks": _analysis_items(payload.get("recommended_playbooks")),
        "need_human_approval": bool(payload.get("need_human_approval")),
        "approval_required": analysis_requires_approval(payload),
        "data_policy": analysis.data_policy,
        "created_at": analysis.created_at.isoformat(),
    }


def analysis_requires_approval(payload: dict[str, Any]) -> bool:
    return (
        bool(payload.get("need_human_approval"))
        and bool(_analysis_items(payload.get("suggested_actions")))
        and bool(recommended_playbook_ids(payload))
    )


def recommended_playbook_ids(payload: dict[str, Any]) -> set[str]:
    return {
        str(item["playbook_id"])
        for item in _analysis_items(payload.get("recommended_playbooks"))
        if isinstance(item, dict) and isinstance(item.get("playbook_id"), str) and item["playbook_id"]
    }


def _analysis_items(value: Any) -> list[Any]:
    return list(value) if isinstance(value, list) else []


def approval_to_dict(approval: ApprovalRequest, public_approval_token: str | None = None) -> dict[str, Any]:
    result: dict[str, Any] = {
        "approval_request_id": approval.approval_request_id,
        "incident_id": approval.incident_id,
        "playbook_id": approval.playbook_id,
        "capability_id": approval.capability_id,
        "risk_level": approval.risk_level,
        "status": approval.status,
        "channel_id": approval.channel_id,
        "approval_group": approval.approval_group,
        "params": approval.params or {},
        "plan_id": approval.plan_id,
        "plan_hash": approval.plan_hash,
        "policy_version": approval.policy_version,
        "policy_hash": approval.policy_hash,
        "decided_by_user_id": approval.decided_by_user_id,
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
        "verification_result": action_run.verification_result or _empty_verification_result(),
        "session_id": action_run.session_id,
        "plan_id": action_run.plan_id,
        "grant_id": action_run.grant_id,
        "agent_task_id": action_run.agent_task_id,
        "result_summary": action_run.result_summary or {},
        "output_redacted": action_run.output_redacted,
    }


def record_audit(session: Session, event_type: str, payload: dict[str, Any], **fields: Any) -> None:
    record_structured_audit(session, event_type, payload, **fields)


def _format_step_output(step: dict[str, Any], field: str) -> str:
    command = str(step.get("command") or "")
    output = str(step.get(field) or "")
    if not command:
        return output
    if not output:
        return f"$ {command}"
    return f"$ {command}\n{output}"


def _build_verification_result(status: str, steps: list[Any]) -> dict[str, Any]:
    checks = [_step_to_check(step) for step in steps if isinstance(step, dict)]
    passed = sum(1 for check in checks if check["status"] == "success")
    total = len(checks)
    if total == 0:
        return _empty_verification_result()
    return {
        "status": "success" if status == "success" and passed == total else "failed",
        "summary": f"{passed} 项检查通过" if passed == total else f"{passed}/{total} 项检查通过",
        "checks": checks,
    }


def _step_to_check(step: dict[str, Any]) -> dict[str, str]:
    command = str(step.get("command") or "")
    stdout = str(step.get("stdout") or "").strip()
    stderr = str(step.get("stderr") or "").strip()
    exit_code = int(step.get("exit_code") or 0)
    return {
        "name": _check_name(command),
        "status": "success" if exit_code == 0 else "failed",
        "message": _check_message(exit_code, stdout, stderr),
    }


def _check_name(command: str) -> str:
    if "command -v" in command:
        return "命令可用性"
    if "nginx -t" in command or "caddy validate" in command:
        return "配置检测"
    if "systemctl reload" in command:
        return "服务重载"
    if "systemctl restart" in command:
        return "服务重启"
    if "systemctl is-active" in command:
        return "服务状态"
    return "命令执行"


def _check_message(exit_code: int, stdout: str, stderr: str) -> str:
    detail = stderr or stdout
    if detail:
        return f"退出码 {exit_code}：{detail}"
    return f"退出码 {exit_code}"


def _empty_verification_result() -> dict[str, Any]:
    return {"status": "not_verified", "summary": "尚未执行验证", "checks": []}


def _evidence_items(evidence: Any) -> Any:
    if isinstance(evidence, dict) and "items" in evidence:
        return evidence["items"]
    return evidence or []
