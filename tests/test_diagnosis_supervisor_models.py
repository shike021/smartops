from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from center.backend.app.models import (
    AIAnalysisRecord,
    AgentSession,
    AgentSupervisorState,
    Base,
    Incident,
)


@pytest.fixture
def session() -> Session:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as database_session:
        yield database_session


def _add_incident_session(session: Session) -> None:
    session.add(
        Incident(
            incident_id="inc_diag_1",
            title="磁盘空间不足",
            severity="high",
            status="open",
            asset_ids=["asset_1"],
            evidence={"event_ids": ["evt_1"]},
            evidence_revision=3,
        )
    )
    session.add(
        AgentSession(
            session_id="ags_diag_1",
            kind="incident_diagnosis",
            goal="诊断事件 inc_diag_1",
            trigger_source="incident",
            incident_id="inc_diag_1",
            asset_ids=["asset_1"],
            evidence_revision=3,
            runtime_mode="diagnosis",
            status="running",
        )
    )
    session.commit()


def test_supervisor_state_is_one_to_one_and_versioned(session: Session) -> None:
    _add_incident_session(session)
    state = AgentSupervisorState(
        session_id="ags_diag_1",
        workflow_kind="incident_diagnosis",
        stage="detected",
        diagnosis_round=0,
        max_diagnosis_rounds=2,
        last_consumed_event_sequence=0,
        version=1,
    )
    session.add(state)
    session.commit()

    stored = session.get(AgentSupervisorState, "ags_diag_1")
    assert stored is not None
    assert stored.stage == "detected"
    assert stored.version == 1
    assert stored.created_at is not None
    assert AgentSupervisorState.__table__.c.created_at.type.timezone is True

    session.expunge(stored)
    session.add(
        AgentSupervisorState(
            session_id="ags_diag_1",
            workflow_kind="incident_diagnosis",
            stage="diagnosing",
        )
    )
    with pytest.raises(IntegrityError):
        session.commit()


def test_diagnosis_analysis_records_agent_provenance(session: Session) -> None:
    _add_incident_session(session)
    record = AIAnalysisRecord(
        analysis_id="ana_diag_1",
        incident_id="inc_diag_1",
        data_policy="minimum_required",
        request_audit={"context_hash": "sha256:abc"},
        response_payload={"summary": "日志增长导致磁盘空间不足"},
        agent_task_id="agtask_diag_1",
        evidence_revision=3,
        diagnosis_round=1,
        request_id="aireq:agtask_diag_1",
        is_final=True,
        prompt_version="diagnosis-v1",
    )
    session.add(record)
    session.commit()

    stored = session.get(AIAnalysisRecord, "ana_diag_1")
    assert stored is not None
    assert stored.agent_task_id == "agtask_diag_1"
    assert stored.evidence_revision == 3
    assert stored.diagnosis_round == 1
    assert stored.request_id == "aireq:agtask_diag_1"
    assert stored.is_final is True
    assert stored.prompt_version == "diagnosis-v1"


def test_diagnosis_analysis_request_id_is_idempotent(session: Session) -> None:
    _add_incident_session(session)
    for analysis_id in ("ana_diag_1", "ana_diag_2"):
        session.add(
            AIAnalysisRecord(
                analysis_id=analysis_id,
                incident_id="inc_diag_1",
                data_policy="minimum_required",
                request_audit={},
                response_payload={},
                request_id="aireq:duplicate",
                is_final=False,
            )
        )

    with pytest.raises(IntegrityError):
        session.commit()
