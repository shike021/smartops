from __future__ import annotations

from datetime import datetime, timezone
from threading import Event
from time import sleep

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from center.backend.app.agents.repository import AgentRuntimeRepository
from center.backend.app.agents.runtime import AgentDispatcher
from center.backend.app.agents.worker import execute_agent_task_message, enqueue_agent_task, run_agent_task_worker
from center.backend.app.db.session import create_sqlite_memory_session_factory, initialize_database
from center.backend.app.models import AgentTask


class _RecordingHandler:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def run(self, task) -> dict[str, object]:
        self.calls.append(task.task_id)
        return {"output_ref": f"agent-output:{task.task_id}"}


class _RecordingMessage:
    def __init__(self) -> None:
        self.calls: list[tuple[object, ...]] = []

    def send(self, *args: object) -> None:
        self.calls.append(args)


class _LongRunningHandler:
    def __init__(self, heartbeat_seen: Event) -> None:
        self.heartbeat_seen = heartbeat_seen

    def run(self, task) -> dict[str, object]:
        assert self.heartbeat_seen.wait(timeout=1)
        return {"output_ref": f"agent-output:{task.task_id}"}


class _SleepingHandler:
    def run(self, task) -> dict[str, object]:
        sleep(0.05)
        return {"output_ref": f"agent-output:{task.task_id}"}


def _enqueue_task(session) -> AgentTask:
    repository = AgentRuntimeRepository(session, now=lambda: datetime(2026, 7, 28, tzinfo=timezone.utc))
    runtime_session = repository.create_session(
        kind="incident_remediation",
        goal="Diagnose incident inc_1",
        trigger_source="incident",
        asset_ids=["asset_1"],
        evidence_revision=1,
        runtime_mode="shadow",
    )
    return repository.enqueue_task(
        runtime_session.session_id,
        "diagnosis",
        "Diagnose incident inc_1",
        {"incident_ref": "inc_1"},
        "incident:inc_1:revision:1:diagnosis",
    )


def test_duplicate_delivery_executes_dispatcher_once() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    handler = _RecordingHandler()

    with session_factory() as session:
        task = _enqueue_task(session)
        dispatcher = AgentDispatcher({"diagnosis": handler})

        first = run_agent_task_worker(session, task.task_id, dispatcher)
        duplicate = run_agent_task_worker(session, task.task_id, dispatcher)

        assert first == {"task_id": task.task_id, "status": "succeeded"}
        assert duplicate == {"task_id": task.task_id, "status": "ignored"}
        assert handler.calls == [task.task_id]
        assert session.get(AgentTask, task.task_id).status == "succeeded"


def test_enqueue_agent_task_sends_only_task_id(monkeypatch) -> None:
    message = _RecordingMessage()
    monkeypatch.setattr("center.backend.app.agents.worker.run_agent_task_message", message)

    enqueue_agent_task("agtask_1")

    assert message.calls == [("agtask_1",)]


def test_long_running_handler_receives_periodic_heartbeat() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    heartbeat_seen = Event()
    heartbeat_calls: list[tuple[str, str]] = []

    def heartbeat(task_id: str, lease_token: str) -> bool:
        heartbeat_calls.append((task_id, lease_token))
        heartbeat_seen.set()
        return True

    with session_factory() as session:
        task = _enqueue_task(session)
        dispatcher = AgentDispatcher({"diagnosis": _LongRunningHandler(heartbeat_seen)})

        result = run_agent_task_worker(
            session,
            task.task_id,
            dispatcher,
            heartbeat=heartbeat,
            heartbeat_interval_seconds=0.01,
        )

        assert result == {"task_id": task.task_id, "status": "succeeded"}
        assert heartbeat_calls
        assert heartbeat_calls[0][0] == task.task_id


def test_message_heartbeat_uses_a_separate_session(tmp_path) -> None:
    engine = create_engine(
        f"sqlite+pysqlite:///{tmp_path / 'agent-heartbeat.db'}",
        connect_args={"check_same_thread": False},
        future=True,
    )
    initialize_database(engine)
    session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)
    with session_factory() as session:
        task = _enqueue_task(session)

    opened_sessions = []

    def tracking_session_factory():
        session = session_factory()
        opened_sessions.append(session)
        return session

    result = execute_agent_task_message(
        task.task_id,
        dispatcher=AgentDispatcher({"diagnosis": _SleepingHandler()}),
        session_factory=tracking_session_factory,
        heartbeat_interval_seconds=0.01,
    )

    assert result == {"task_id": task.task_id, "status": "succeeded"}
    assert len(opened_sessions) >= 2
    assert opened_sessions[0] is not opened_sessions[1]
