from __future__ import annotations

from datetime import datetime, timezone
from threading import Event
from time import monotonic, sleep

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from center.backend.app.agents.repository import AgentRuntimeRepository
from center.backend.app.agents.runtime import AgentDispatcher
from center.backend.app.agents.worker import (
    execute_agent_task_message,
    enqueue_agent_task,
    get_agent_dispatcher,
    run_agent_task_worker,
)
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


class _CancellationAwareDispatcher:
    def __init__(self, heartbeat_seen: Event) -> None:
        self.heartbeat_seen = heartbeat_seen
        self.cancelled = Event()
        self.cancel_calls: list[tuple[str, str]] = []

    def dispatch(self, task) -> dict[str, object]:
        assert self.heartbeat_seen.wait(timeout=1)
        assert self.cancelled.wait(timeout=1)
        return {"output_ref": f"agent-output:{task.task_id}"}

    def cancel_active(self, task_id: str, reason: str) -> bool:
        self.cancel_calls.append((task_id, reason))
        self.cancelled.set()
        return True


def _reject_heartbeat(_task_id: str, _lease_token: str, _timeout_seconds: float) -> bool:
    return False


def _raise_heartbeat_error(_task_id: str, _lease_token: str, _timeout_seconds: float) -> bool:
    raise RuntimeError("database unavailable")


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


def test_production_factory_keeps_legacy_dispatcher_until_runtime_cutover() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    with session_factory() as session:
        dispatcher = get_agent_dispatcher(session, collection_enqueuer=lambda _run_id: None)

    assert type(dispatcher) is AgentDispatcher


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

    def heartbeat(task_id: str, lease_token: str, timeout_seconds: float) -> bool:
        heartbeat_calls.append((task_id, lease_token))
        assert timeout_seconds == 0.5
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
            heartbeat_call_timeout_seconds=0.5,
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


@pytest.mark.parametrize(
    ("heartbeat", "error_category"),
    [
        (_reject_heartbeat, "heartbeat_rejected"),
        (_raise_heartbeat_error, "heartbeat_error"),
    ],
)
def test_heartbeat_failure_prevents_successful_completion(heartbeat, error_category: str) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    heartbeat_attempted = Event()

    def recording_heartbeat(task_id: str, lease_token: str, timeout_seconds: float) -> bool:
        heartbeat_attempted.set()
        return heartbeat(task_id, lease_token, timeout_seconds)

    with session_factory() as session:
        task = _enqueue_task(session)
        dispatcher = AgentDispatcher({"diagnosis": _LongRunningHandler(heartbeat_attempted)})

        with pytest.raises(RuntimeError, match="heartbeat"):
            run_agent_task_worker(
                session,
                task.task_id,
                dispatcher,
                heartbeat=recording_heartbeat,
                heartbeat_interval_seconds=0.01,
            )

        failed = session.get(AgentTask, task.task_id)
        assert failed is not None
        assert failed.status == "retryable"
        assert failed.error_category == error_category


def test_heartbeat_rejection_notifies_cancellation_aware_dispatcher() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    heartbeat_seen = Event()
    dispatcher = _CancellationAwareDispatcher(heartbeat_seen)

    def reject_heartbeat(_task_id: str, _lease_token: str, _timeout_seconds: float) -> bool:
        heartbeat_seen.set()
        return False

    with session_factory() as session:
        task = _enqueue_task(session)

        with pytest.raises(RuntimeError, match="heartbeat"):
            run_agent_task_worker(
                session,
                task.task_id,
                dispatcher,  # type: ignore[arg-type]
                heartbeat=reject_heartbeat,
                heartbeat_interval_seconds=0.01,
            )

        assert dispatcher.cancel_calls == [(task.task_id, "lease_lost")]


def test_slow_heartbeat_finishes_within_callback_deadline() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    heartbeat_started = Event()
    heartbeat_finished = Event()

    def bounded_heartbeat(_task_id: str, _lease_token: str, timeout_seconds: float) -> bool:
        heartbeat_started.set()
        try:
            sleep(timeout_seconds)
            return False
        finally:
            heartbeat_finished.set()

    with session_factory() as session:
        task = _enqueue_task(session)
        dispatcher = AgentDispatcher({"diagnosis": _LongRunningHandler(heartbeat_started)})
        started_at = monotonic()
        with pytest.raises(RuntimeError, match="heartbeat"):
            run_agent_task_worker(
                session,
                task.task_id,
                dispatcher,
                heartbeat=bounded_heartbeat,
                heartbeat_interval_seconds=0.01,
                heartbeat_call_timeout_seconds=0.02,
                heartbeat_shutdown_timeout_seconds=0.1,
            )

        assert monotonic() - started_at < 0.5
        assert heartbeat_finished.is_set()
        failed = session.get(AgentTask, task.task_id)
        assert failed is not None
        assert failed.status == "retryable"
        assert failed.error_category == "heartbeat_rejected"


@pytest.mark.parametrize(
    "worker_options",
    [
        {"heartbeat_interval_seconds": 0},
        {"heartbeat_call_timeout_seconds": 0},
        {"heartbeat_shutdown_timeout_seconds": 0},
    ],
)
def test_invalid_heartbeat_timing_does_not_claim_task(worker_options: dict[str, float]) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    with session_factory() as session:
        task = _enqueue_task(session)

        with pytest.raises(ValueError, match="heartbeat"):
            run_agent_task_worker(
                session,
                task.task_id,
                AgentDispatcher({"diagnosis": _RecordingHandler()}),
                heartbeat=lambda _task_id, _lease_token, _timeout_seconds: True,
                **worker_options,
            )

        unchanged = session.get(AgentTask, task.task_id)
        assert unchanged is not None
        assert unchanged.status == "queued"
        assert unchanged.attempts == 0
