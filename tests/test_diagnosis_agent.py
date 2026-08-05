from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from aiops_common.agent_contracts import (
    DiagnosisCause,
    DiagnosisEvidenceRef,
    DiagnosisResult,
    RecommendedPlaybook,
    RequestedObservation,
    SuggestedAction,
)
from center.backend.app.agents.diagnosis import DiagnosisAgent
from center.backend.app.agents.repository import AgentRuntimeRepository, ClaimedAgentTask
from center.backend.app.agents.tool_registry import ToolExecutionError
from center.backend.app.models import (
    AIAnalysisRecord,
    AgentEvent,
    AgentTask,
    ApprovalRequest,
    Asset,
    Base,
    Incident,
    LogEvent,
)


class FakeDiagnosisModel:
    def __init__(self, result: DiagnosisResult) -> None:
        self.result = result
        self.calls: list[dict[str, Any]] = []

    def call(self, **kwargs: Any) -> DiagnosisResult:
        self.calls.append(kwargs)
        assert kwargs["workload"] == "incident_diagnosis"
        assert kwargs["response_type"] is DiagnosisResult
        return self.result


@pytest.fixture
def session() -> Session:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as database_session:
        database_session.add(
            Asset(
                asset_id="asset_diag",
                hostname="web-01",
                ip="10.0.0.10",
                ssh_port=22,
                asset_type="nginx",
                os_type="linux",
                tags=[],
            )
        )
        database_session.add(
            Incident(
                incident_id="inc_diag",
                title="Nginx 配置检测失败",
                severity="high",
                status="open",
                asset_ids=["asset_diag"],
                evidence={"event_ids": ["evt_diag"]},
                evidence_revision=2,
            )
        )
        database_session.add(
            LogEvent(
                event_id="evt_diag",
                asset_id="asset_diag",
                source_type="nginx_config_status",
                timestamp=datetime.now(timezone.utc),
                severity="error",
                message="nginx configuration test failed",
                fingerprint="fp_diag",
            )
        )
        database_session.commit()
        yield database_session


def _claimed_task(
    session: Session,
    *,
    evidence_revision: int = 2,
    diagnosis_round: int = 0,
    data_policy: str | None = None,
) -> ClaimedAgentTask:
    repository = AgentRuntimeRepository(session)
    runtime_session = repository.create_session(
        kind="incident_diagnosis",
        goal="诊断事件 inc_diag",
        trigger_source="incident",
        incident_id="inc_diag",
        asset_ids=["asset_diag"],
        evidence_revision=evidence_revision,
        runtime_mode="diagnosis",
    )
    input_refs: dict[str, Any] = {
        "incident_id": "inc_diag",
        "evidence_revision": evidence_revision,
        "diagnosis_round": diagnosis_round,
    }
    if data_policy is not None:
        input_refs["data_policy"] = data_policy
    task = repository.enqueue_task(
        runtime_session.session_id,
        "diagnosis",
        "分析当前证据并给出结构化结论",
        input_refs,
        f"incident:inc_diag:revision:{evidence_revision}:diagnosis:{diagnosis_round}",
    )
    claimed = repository.claim_task(task.task_id)
    assert claimed is not None
    return claimed


def _actionable_result() -> DiagnosisResult:
    return DiagnosisResult(
        summary="现有证据表明 Nginx 配置检测失败，需要人工复核后执行配置检测 Playbook。",
        severity="high",
        confidence=0.9,
        possible_causes=[
            DiagnosisCause(category="configuration", summary="Nginx 配置存在语法错误", confidence=0.85)
        ],
        evidence=[
            DiagnosisEvidenceRef(evidence_id="evt_diag", summary="Nginx 配置检测返回失败")
        ],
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


def test_final_actionable_diagnosis_is_persisted_without_approval(session: Session) -> None:
    model = FakeDiagnosisModel(_actionable_result())
    task = _claimed_task(session)

    dispatch = DiagnosisAgent(session, model_client=model).run(task)

    assert dispatch.output_summary["outcome"] == "final_actionable"
    analysis = session.scalar(select(AIAnalysisRecord))
    assert analysis is not None
    assert analysis.agent_task_id == task.task_id
    assert analysis.evidence_revision == 2
    assert analysis.is_final is True
    assert analysis.prompt_version == "diagnosis-v1"
    assert analysis.response_payload["needs_action"] is True
    assert session.scalar(select(func.count()).select_from(ApprovalRequest)) == 0
    event = session.scalar(select(AgentEvent).where(AgentEvent.causation_id == task.task_id))
    assert event is not None
    assert event.event_type == "diagnosis.completed"
    assert "summary" not in event.payload


def test_diagnosis_persists_operator_data_policy(session: Session) -> None:
    model = FakeDiagnosisModel(_actionable_result())
    task = _claimed_task(session, data_policy="full_raw_authorized")

    dispatch = DiagnosisAgent(session, model_client=model).run(task)

    assert dispatch.output_summary["outcome"] == "final_actionable"
    analysis = session.scalar(select(AIAnalysisRecord))
    assert analysis is not None
    assert analysis.data_policy == "full_raw_authorized"
    assert analysis.request_audit["data_policy"] == "full_raw_authorized"
    assert analysis.request_audit["contains_raw_logs"] is True


def test_diagnosis_observation_request_is_intermediate_and_creates_no_child_task(
    session: Session,
) -> None:
    result = DiagnosisResult(
        summary="当前证据不足，需要补充主机基础观测。",
        severity="medium",
        confidence=0.45,
        possible_causes=[],
        evidence=[DiagnosisEvidenceRef(evidence_id="evt_diag", summary="仅有配置失败结果")],
        suggested_actions=[
            SuggestedAction(kind="observe", summary="补充基础观测", reason="需要确认系统资源状态")
        ],
        recommended_playbooks=[],
        needs_action=False,
        requested_observation=RequestedObservation(
            template_id="nginx_basic_collect",
            asset_ids=["asset_diag"],
            reason="需要采集 Nginx 服务和配置状态",
        ),
    )
    task = _claimed_task(session)

    dispatch = DiagnosisAgent(session, model_client=FakeDiagnosisModel(result)).run(task)

    assert dispatch.output_summary["outcome"] == "observation_requested"
    analysis = session.scalar(select(AIAnalysisRecord))
    assert analysis is not None and analysis.is_final is False
    child_count = session.scalar(
        select(func.count()).select_from(AgentTask).where(AgentTask.agent_type != "diagnosis")
    )
    assert child_count == 0


def test_stale_diagnosis_does_not_call_model_or_persist_analysis(session: Session) -> None:
    model = FakeDiagnosisModel(_actionable_result())
    task = _claimed_task(session, evidence_revision=1)

    dispatch = DiagnosisAgent(session, model_client=model).run(task)

    assert dispatch.output_summary["outcome"] == "stale"
    assert model.calls == []
    assert session.scalar(select(func.count()).select_from(AIAnalysisRecord)) == 0
    event = session.scalar(select(AgentEvent).where(AgentEvent.causation_id == task.task_id))
    assert event is not None and event.event_type == "diagnosis.stale"


def test_diagnosis_rejects_invented_evidence_reference(session: Session) -> None:
    result = _actionable_result().model_copy(
        update={
            "evidence": [
                DiagnosisEvidenceRef(evidence_id="evt_invented", summary="不存在的证据")
            ]
        }
    )
    task = _claimed_task(session)

    with pytest.raises(ToolExecutionError, match="diagnosis_policy_violation") as error:
        DiagnosisAgent(session, model_client=FakeDiagnosisModel(result)).run(task)

    assert error.value.retryable is False
    assert session.scalar(select(func.count()).select_from(AIAnalysisRecord)) == 0


@pytest.mark.parametrize("invalid_kind", ["unregistered", "invalid_param"])
def test_diagnosis_rejects_unregistered_playbook_and_invalid_params(
    session: Session,
    invalid_kind: str,
) -> None:
    result = (
        _actionable_result().model_copy(
            update={
                "recommended_playbooks": [
                    RecommendedPlaybook(playbook_id="invented_fix", reason="不存在", params={})
                ]
            }
        )
        if invalid_kind == "unregistered"
        else _actionable_result().model_copy(
            update={
                "recommended_playbooks": [
                    RecommendedPlaybook(
                        playbook_id="nginx_config_test",
                        reason="参数越界",
                        params={"service_name": "apache"},
                    )
                ]
            }
        )
    )
    task = _claimed_task(session)
    with pytest.raises(ToolExecutionError, match="diagnosis_policy_violation") as error:
        DiagnosisAgent(session, model_client=FakeDiagnosisModel(result)).run(task)
    assert error.value.retryable is False
