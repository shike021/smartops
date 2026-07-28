from __future__ import annotations

from datetime import timezone
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, StatementError

from center.backend.app.agents.contracts import AgentEventEnvelope, new_agent_id
from center.backend.app.db.session import create_engine_for_url, create_sqlite_memory_session_factory, initialize_database
from center.backend.app.models import AgentEvent, AgentSession, AgentStep, AgentTask, AgentToolCall


def _add_session(session) -> AgentSession:
    item = AgentSession(
        session_id="ags_1",
        kind="incident_remediation",
        goal="Investigate incident inc_1",
        trigger_source="incident",
        incident_id=None,
        asset_ids=["asset_1"],
        runtime_mode="shadow",
        status="created",
    )
    session.add(item)
    session.commit()
    return item


def test_agent_runtime_contract_rejects_unknown_agent() -> None:
    with pytest.raises(ValidationError):
        AgentEventEnvelope(
            event_id="agevt_1",
            session_id="ags_1",
            event_type="task.created",
            producer="unknown",
            correlation_id="inc_1",
            causation_id="agtask_1",
            payload={},
        )


def test_agent_event_envelope_is_strict_and_uses_utc() -> None:
    envelope = AgentEventEnvelope(
        event_id="agevt_1",
        session_id="ags_1",
        event_type="task.created",
        producer="supervisor",
        correlation_id="inc_1",
    )

    assert envelope.schema_version == "v1"
    assert envelope.payload == {}
    assert envelope.occurred_at.tzinfo is timezone.utc
    with pytest.raises(ValidationError):
        AgentEventEnvelope(**envelope.model_dump(), ignored_field=True)


def test_agent_event_envelope_rejects_nested_secret_like_payloads() -> None:
    with pytest.raises(ValidationError, match="secret-like field"):
        AgentEventEnvelope(
            event_id="agevt_1",
            session_id="ags_1",
            event_type="task.created",
            producer="supervisor",
            correlation_id="inc_1",
            payload={"connection": {"api_key": "never-store-me"}},
        )

    with pytest.raises(ValidationError, match="secret-like field"):
        AgentEventEnvelope(
            event_id="agevt_2",
            session_id="ags_1",
            event_type="task.created",
            producer="supervisor",
            correlation_id="inc_1",
            payload={"connection": {"clientSecret": "never-store-me", "ssh_key": "never-store-me"}},
        )

    for field_name in ("ssh_key", "privatekey", "pem"):
        with pytest.raises(ValidationError, match="secret-like field"):
            AgentEventEnvelope(
                event_id="agevt_3",
                session_id="ags_1",
                event_type="task.created",
                producer="supervisor",
                correlation_id="inc_1",
                payload={"connection": {field_name: "never-store-me"}},
            )


def test_agent_ids_use_runtime_prefixes() -> None:
    assert new_agent_id("ags_").startswith("ags_")
    assert new_agent_id("agtask_").startswith("agtask_")
    assert new_agent_id("agstep_").startswith("agstep_")
    assert new_agent_id("agevt_").startswith("agevt_")
    assert new_agent_id("agtc_").startswith("agtc_")


def test_agent_task_idempotency_key_is_unique() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    with session_factory() as session:
        _add_session(session)
        session.add_all(
            [
                AgentTask(
                    task_id="agtask_1",
                    session_id="ags_1",
                    agent_type="supervisor",
                    objective="plan",
                    idempotency_key="incident:inc_1:rev:1",
                ),
                AgentTask(
                    task_id="agtask_2",
                    session_id="ags_1",
                    agent_type="supervisor",
                    objective="plan",
                    idempotency_key="incident:inc_1:rev:1",
                ),
            ]
        )
        with pytest.raises(IntegrityError):
            session.commit()


def test_agent_event_sequence_is_unique_within_a_session() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    with session_factory() as session:
        _add_session(session)
        session.add_all(
            [
                AgentEvent(
                    event_id="agevt_1",
                    session_id="ags_1",
                    sequence=1,
                    event_type="session.created",
                    producer="supervisor",
                    payload={},
                    correlation_id="inc_1",
                ),
                AgentEvent(
                    event_id="agevt_2",
                    session_id="ags_1",
                    sequence=1,
                    event_type="task.created",
                    producer="supervisor",
                    payload={},
                    correlation_id="inc_1",
                ),
            ]
        )
        with pytest.raises(IntegrityError):
            session.commit()


def test_agent_step_cannot_reference_a_task_from_another_session() -> None:
    engine, session_factory = create_sqlite_memory_session_factory(enforce_foreign_keys=True)
    initialize_database(engine)

    with session_factory() as session:
        _add_session(session)
        session.add(
            AgentSession(
                session_id="ags_2",
                kind="incident_remediation",
                goal="Investigate incident inc_2",
                trigger_source="incident",
                asset_ids=[],
                runtime_mode="shadow",
                status="created",
            )
        )
        session.add(
            AgentTask(
                task_id="agtask_1",
                session_id="ags_1",
                agent_type="supervisor",
                objective="plan",
                idempotency_key="incident:inc_1:rev:1",
            )
        )
        session.commit()
        session.add(
            AgentStep(
                step_id="agstep_1",
                session_id="ags_2",
                task_id="agtask_1",
                agent_type="supervisor",
                status="running",
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()


def test_center_sqlite_database_connections_enable_foreign_keys(tmp_path: Path) -> None:
    engine = create_engine_for_url(f"sqlite+pysqlite:///{tmp_path / 'center.db'}")

    with engine.connect() as connection:
        assert connection.scalar(text("PRAGMA foreign_keys")) == 1


def test_agent_runtime_models_reject_secret_like_json_before_persistence() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    with session_factory() as session:
        _add_session(session)
        session.add(
            AgentTask(
                task_id="agtask_1",
                session_id="ags_1",
                agent_type="supervisor",
                objective="plan",
                input_refs={"credential": {"private_key": "do-not-store"}},
                idempotency_key="incident:inc_1:rev:1",
            )
        )
        with pytest.raises(StatementError, match="secret-like field"):
            session.commit()


def test_agent_runtime_models_enforce_agent_type_status_and_prefixes() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    with session_factory() as session:
        session.add(
            AgentSession(
                session_id="wrong_1",
                kind="incident_remediation",
                goal="Investigate incident inc_1",
                trigger_source="incident",
                asset_ids=[],
                runtime_mode="shadow",
                status="not-a-status",
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()


def test_agent_runtime_model_prefix_checks_require_literal_underscores() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    with session_factory() as session:
        session.add(
            AgentSession(
                session_id="agsXnot-a-runtime-id",
                kind="incident_remediation",
                goal="Investigate incident inc_1",
                trigger_source="incident",
                asset_ids=[],
                runtime_mode="shadow",
                status="created",
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()


def test_agent_steps_and_tool_calls_reference_durable_runtime_rows() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    with session_factory() as session:
        _add_session(session)
        task = AgentTask(
            task_id="agtask_1",
            session_id="ags_1",
            agent_type="supervisor",
            objective="plan",
            idempotency_key="incident:inc_1:rev:1",
        )
        step = AgentStep(
            step_id="agstep_1",
            session_id="ags_1",
            task_id="agtask_1",
            agent_type="supervisor",
            status="running",
        )
        tool_call = AgentToolCall(
            tool_call_id="agtc_1",
            step_id="agstep_1",
            tool_name="asset.read",
            tool_version="v1",
            risk_level="R0",
            input_hash="abc123",
            status="succeeded",
        )
        session.add(task)
        session.commit()
        session.add(step)
        session.commit()
        session.add(tool_call)
        session.commit()

        assert session.get(AgentToolCall, "agtc_1").tool_name == "asset.read"
