from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from sqlalchemy import func, select

from aiops_common.agent_contracts import (
    DiagnosisCause,
    DiagnosisEvidenceRef,
    DiagnosisResult,
    RecommendedPlaybook,
    RequestedObservation,
    SuggestedAction,
)
from aiops_common.license import LicenseClaims
from center.backend.app.agents.observation import publish_observation_event
from center.backend.app.agents.repository import AgentRuntimeRepository
from center.backend.app.agents.supervisor_reconciler import reconcile_supervisor_events
from center.backend.app.agents.worker import get_agent_dispatcher, run_agent_task_worker
from center.backend.app.db.session import create_sqlite_memory_session_factory, initialize_database
from center.backend.app.models import (
    AIAnalysisRecord,
    AgentEvent,
    AgentSession,
    AgentSupervisorState,
    AgentTask,
    ApprovalRequest,
    Asset,
    CollectionRun,
    Incident,
    LogEvent,
)
from center.backend.app.services.licenses import LicenseStatusRepository


class RoundAwareModel:
    """Simulated Cloud model that answers per diagnosis round."""

    def __init__(self, results: dict[int, DiagnosisResult]) -> None:
        self.results = results
        self.calls: list[dict[str, Any]] = []

    def call(self, **kwargs: Any) -> DiagnosisResult:
        self.calls.append(kwargs)
        assert kwargs["workload"] == "incident_diagnosis"
        assert kwargs["response_type"] is DiagnosisResult
        context = kwargs["context"]
        incident = context["dynamic_evidence"]["incident"]
        return self.results[incident["diagnosis_round"]]


def _seed_license(session: Any) -> None:
    now = datetime.now(timezone.utc)
    claims = LicenseClaims(
        license_id="lic_e2e",
        customer_id="cust_1",
        partner_id="partner_1",
        installation_id="inst_e2e",
        max_assets=10,
        enabled_features=["ai_analysis", "collection"],
        allowed_modes=["diagnosis", "active"],
        issued_at=now - timedelta(days=1),
        expires_at=now + timedelta(days=30),
        grace_period_days=7,
    )
    LicenseStatusRepository(session).upsert(
        claims,
        "active",
        now,
        signed_license_token="e2e-installation-token",
    )


def _observation_request_result() -> DiagnosisResult:
    return DiagnosisResult(
        summary="当前证据不足，需要补充 Nginx 服务观测。",
        severity="high",
        confidence=0.4,
        possible_causes=[],
        evidence=[DiagnosisEvidenceRef(evidence_id="evt_e2e", summary="Nginx 服务状态异常")],
        suggested_actions=[
            SuggestedAction(kind="observe", summary="补充基础观测", reason="确认服务状态")
        ],
        recommended_playbooks=[],
        needs_action=False,
        requested_observation=RequestedObservation(
            template_id="nginx_basic_collect",
            asset_ids=["asset_web"],
            reason="需要采集 Nginx 服务和配置状态",
        ),
    )


def _final_actionable_result() -> DiagnosisResult:
    return DiagnosisResult(
        summary="Nginx 服务状态异常，建议执行已注册的配置检测。",
        severity="high",
        confidence=0.9,
        possible_causes=[
            DiagnosisCause(category="configuration", summary="Nginx 配置存在异常", confidence=0.8)
        ],
        evidence=[DiagnosisEvidenceRef(evidence_id="evt_e2e", summary="Nginx 服务状态异常")],
        suggested_actions=[
            SuggestedAction(
                kind="playbook",
                summary="执行已注册的 Nginx 配置检测",
                reason="确认配置是否仍然无效",
                playbook_id="nginx_config_test",
            )
        ],
        recommended_playbooks=[
            RecommendedPlaybook(
                playbook_id="nginx_config_test",
                reason="该 Playbook 只执行受控配置检测",
                params={"service_name": "nginx"},
            )
        ],
        needs_action=True,
    )


def _queued_tasks(session: Any, agent_type: str) -> list[AgentTask]:
    return list(
        session.scalars(
            select(AgentTask)
            .where(
                AgentTask.agent_type == agent_type,
                AgentTask.status.in_(("queued", "retryable")),
            )
            .order_by(AgentTask.created_at)
        )
    )


def _run_pending_agent(session: Any, dispatcher: Any, agent_type: str) -> None:
    if agent_type == "supervisor":
        # The Scheduler recovery path projects unconsumed diagnosis/observation
        # events into idempotent Supervisor tasks before dispatch.
        reconcile_supervisor_events(session)
    tasks = _queued_tasks(session, agent_type)
    assert tasks, f"expected a queued {agent_type} task"
    for task in tasks:
        run_agent_task_worker(session, task.task_id, dispatcher)


def _complete_collection_run(session: Any, run_id: str) -> None:
    run = session.get(CollectionRun, run_id)
    assert run is not None
    run.status = "success"
    run.total_assets = 1
    run.success_assets = 1
    run.failed_assets = 0
    run.asset_results = [
        {
            "asset_id": "asset_web",
            "status": "success",
            "event_count": 1,
            "command_count": 1,
            "failed_command_count": 0,
        }
    ]
    run.evidence_refs = ["collection_run:e2e_collection"]
    run.ended_at = datetime.now(timezone.utc)
    session.commit()
    published = publish_observation_event(session, run_id)
    assert published is True


def test_end_to_end_detection_to_awaiting_operator(monkeypatch) -> None:
    monkeypatch.setenv("SMARTOPS_AGENT_RUNTIME_MODE", "diagnosis")
    monkeypatch.setenv("SMARTOPS_AGENT_RUNTIME_APPROVED_STAGE", "active")
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with session_factory() as session:
        _seed_license(session)
        session.add(
            Asset(
                asset_id="asset_web",
                hostname="web-01",
                ip="10.0.0.1",
                asset_type="nginx",
                os_type="linux",
                tags=[],
            )
        )
        session.add(
            CollectionRun(
                run_id="run_e2e",
                job_id="job_e2e",
                status="success",
                trigger_source="scheduled",
            )
        )
        session.add(
            LogEvent(
                event_id="evt_e2e",
                collection_run_id="run_e2e",
                asset_id="asset_web",
                source_type="nginx_service_status",
                timestamp=datetime.now(timezone.utc),
                severity="high",
                message="inactive",
                fingerprint="fp_e2e",
            )
        )
        session.commit()

        model = RoundAwareModel(
            {0: _observation_request_result(), 1: _final_actionable_result()}
        )
        dispatcher = get_agent_dispatcher(
            session,
            collection_enqueuer=lambda run_id: None,
            diagnosis_model_factory=lambda session_id: model,
        )
        assert dispatcher.has_handler("supervisor")
        assert dispatcher.has_handler("diagnosis")

        # ---- Detection routes the incident to the Supervisor ----
        repository = AgentRuntimeRepository(session)
        detection_task = repository.enqueue_task(
            _incident_session_id(session),
            "detection",
            "检测采集结果 run_e2e",
            {"collection_run_id": "run_e2e", "purpose": "scheduled"},
            "detection:e2e",
        )
        run_agent_task_worker(session, detection_task.task_id, dispatcher)
        incident = session.scalar(select(Incident))
        assert incident is not None
        assert session.scalar(
            select(func.count()).select_from(AgentEvent).where(AgentEvent.event_type == "detection.completed")
        ) == 1

        # ---- Supervisor creates diagnosis round 0 ----
        _run_pending_agent(session, dispatcher, "supervisor")
        state = session.scalar(select(AgentSupervisorState))
        assert state is not None and state.stage == "diagnosing"
        diagnosis_tasks = session.scalars(
            select(AgentTask).where(AgentTask.agent_type == "diagnosis")
        ).all()
        assert len(diagnosis_tasks) == 1
        assert diagnosis_tasks[0].input_refs["diagnosis_round"] == 0

        # ---- Diagnosis round 0 requests supplementary observation ----
        _run_pending_agent(session, dispatcher, "diagnosis")
        intermediate = session.scalars(select(AIAnalysisRecord)).all()
        assert len(intermediate) == 1
        assert intermediate[0].is_final is False
        assert session.scalar(
            select(func.count()).select_from(AgentEvent).where(AgentEvent.event_type == "diagnosis.observation_requested")
        ) == 1
        assert session.scalar(select(func.count()).select_from(ApprovalRequest)) == 0

        # ---- Supervisor creates observation round 1 ----
        _run_pending_agent(session, dispatcher, "supervisor")
        state = session.scalar(select(AgentSupervisorState))
        assert state.stage == "observing"
        observation_task = session.scalar(
            select(AgentTask).where(AgentTask.agent_type == "observation")
        )
        assert observation_task is not None
        assert observation_task.input_refs["purpose"] == "diagnosis_followup"

        # ---- Observation completes and publishes its event ----
        _run_pending_agent(session, dispatcher, "observation")
        queued_run = session.scalar(
            select(CollectionRun).where(CollectionRun.agent_task_id == observation_task.task_id)
        )
        assert queued_run is not None
        _complete_collection_run(session, queued_run.run_id)
        assert session.scalar(
            select(func.count()).select_from(AgentEvent).where(AgentEvent.event_type == "observation.completed")
        ) == 1

        # ---- Supervisor creates diagnosis round 1 ----
        _run_pending_agent(session, dispatcher, "supervisor")
        state = session.scalar(select(AgentSupervisorState))
        assert state.stage == "diagnosing"
        assert state.diagnosis_round == 1

        # ---- Diagnosis round 1 produces a final actionable result ----
        _run_pending_agent(session, dispatcher, "diagnosis")
        final_analyses = session.scalars(
            select(AIAnalysisRecord).where(AIAnalysisRecord.is_final.is_(True))
        ).all()
        assert len(final_analyses) == 1

        # ---- Supervisor reaches awaiting_operator ----
        _run_pending_agent(session, dispatcher, "supervisor")
        state = session.scalar(select(AgentSupervisorState))
        assert state.stage == "awaiting_operator"

        # The diagnosis flow never creates an approval request.
        assert session.scalar(select(func.count()).select_from(ApprovalRequest)) == 0
        # The workflow uses only the expected agent types.
        agent_types = set(session.scalars(select(AgentTask.agent_type)))
        assert agent_types <= {"detection", "supervisor", "diagnosis", "observation"}


def _incident_session_id(session: Any) -> str:
    runtime_session = session.scalar(select(AgentSession))
    if runtime_session is not None:
        return runtime_session.session_id
    runtime_session = AgentRuntimeRepository(session).create_session(
        kind="incident_detected",
        goal="检测采集结果",
        trigger_source="scheduled",
        asset_ids=["asset_web"],
        runtime_mode="diagnosis",
    )
    return runtime_session.session_id


def test_scheduler_reconciliation_recovers_unprojected_event(monkeypatch) -> None:
    monkeypatch.setenv("SMARTOPS_AGENT_RUNTIME_MODE", "diagnosis")
    monkeypatch.setenv("SMARTOPS_AGENT_RUNTIME_APPROVED_STAGE", "active")
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with session_factory() as session:
        _seed_license(session)
        session.add(
            Asset(
                asset_id="asset_web",
                hostname="web-01",
                ip="10.0.0.1",
                asset_type="nginx",
                os_type="linux",
                tags=[],
            )
        )
        session.commit()
        runtime_session = AgentRuntimeRepository(session).create_session(
            kind="incident_diagnosis",
            goal="诊断事件",
            trigger_source="incident",
            incident_id="inc_recover",
            asset_ids=["asset_web"],
            evidence_revision=1,
            runtime_mode="diagnosis",
        )
        from center.backend.app.agents.contracts import AgentEventEnvelope, new_agent_id

        AgentRuntimeRepository(session).append_event(
            AgentEventEnvelope(
                event_id=new_agent_id("agevt_"),
                session_id=runtime_session.session_id,
                event_type="detection.completed",
                producer="detection",
                correlation_id="inc_recover",
                payload={
                    "incident_id": "inc_recover",
                    "evidence_revision": 1,
                    "severity": "high",
                    "outcome": "created",
                },
            )
        )
        session.commit()

        routed = reconcile_supervisor_events(session)

        assert len(routed) == 1
        supervisor_task = session.scalar(
            select(AgentTask).where(AgentTask.agent_type == "supervisor")
        )
        assert supervisor_task is not None
        assert supervisor_task.input_refs == {"event_id": routed[0]}
