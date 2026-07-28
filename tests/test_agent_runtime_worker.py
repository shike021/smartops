from __future__ import annotations

from datetime import datetime, timezone

from center.backend.app.agents.repository import AgentRuntimeRepository
from center.backend.app.agents.runtime import AgentDispatcher
from center.backend.app.agents.worker import enqueue_agent_task, run_agent_task_worker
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
