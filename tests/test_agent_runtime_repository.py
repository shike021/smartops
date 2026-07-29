from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from center.backend.app.agents.contracts import AgentEventEnvelope
from center.backend.app.agents.repository import AgentRuntimeRepository
from center.backend.app.db.session import create_sqlite_memory_session_factory, initialize_database
from center.backend.app.models import (
    AgentEvent,
    AgentSession,
    AgentStep,
    AgentTask,
    CollectionJob,
    CollectionRun,
)


def _repository(now: datetime):
    engine, session_factory = create_sqlite_memory_session_factory(enforce_foreign_keys=True)
    initialize_database(engine)
    return session_factory, lambda session: AgentRuntimeRepository(session, now=lambda: now)


def _session(repo: AgentRuntimeRepository) -> str:
    return repo.create_session(
        kind="incident_remediation",
        goal="Diagnose incident inc_1",
        trigger_source="incident",
        incident_id=None,
        asset_ids=["asset_1"],
        evidence_revision=1,
        runtime_mode="shadow",
    ).session_id


def test_duplicate_enqueue_returns_existing_task() -> None:
    now = datetime(2026, 7, 28, tzinfo=timezone.utc)
    session_factory, repository_for = _repository(now)

    with session_factory() as session:
        repo = repository_for(session)
        session_id = _session(repo)
        first = repo.enqueue_task(session_id, "diagnosis", "diagnose", {}, "incident:inc_1:revision:1:diagnosis")
        second = repo.enqueue_task(session_id, "diagnosis", "diagnose", {}, "incident:inc_1:revision:1:diagnosis")

        assert second.task_id == first.task_id
        assert session.query(AgentTask).count() == 1


def test_only_one_worker_claims_a_task_and_stale_lease_cannot_complete() -> None:
    now = datetime(2026, 7, 28, tzinfo=timezone.utc)
    session_factory, repository_for = _repository(now)
    with session_factory() as setup_session:
        setup_repo = repository_for(setup_session)
        session_id = _session(setup_repo)
        task = setup_repo.enqueue_task(session_id, "diagnosis", "diagnose", {}, "task:1")

    with session_factory() as first_session, session_factory() as second_session:
        first_repo = repository_for(first_session)
        second_repo = repository_for(second_session)
        claimed = first_repo.claim_task(task.task_id, lease_seconds=300)

        assert claimed is not None
        runtime_session = first_session.get(AgentSession, task.session_id)
        assert runtime_session.version == 2
        assert first_repo.update_session_status(
            task.session_id,
            "completed",
            expected_version=1,
        ) is None
        assert second_repo.claim_task(task.task_id, lease_seconds=300) is None
        assert first_repo.complete_task(task.task_id, "stale-token", {"result": "ignored"}) is False
        assert first_repo.complete_task(task.task_id, claimed.lease_token, {"result": "complete"}) is True
        assert first_session.get(AgentTask, task.task_id).status == "succeeded"
        assert first_session.get(AgentSession, task.session_id).status == "completed"


def test_expired_lease_cannot_complete_defer_or_fail_task() -> None:
    now = datetime(2026, 7, 28, tzinfo=timezone.utc)
    session_factory, repository_for = _repository(now)
    with session_factory() as session:
        repo = repository_for(session)
        task = repo.enqueue_task(_session(repo), "observation", "observe", {}, "task:expired")
        claimed = repo.claim_task(task.task_id, lease_seconds=60)
        assert claimed is not None
        expired_repo = AgentRuntimeRepository(
            session,
            now=lambda: now + timedelta(seconds=61),
        )

        assert expired_repo.complete_task(task.task_id, claimed.lease_token, {}) is False
        assert expired_repo.defer_task(task.task_id, claimed.lease_token, {}) is False
        assert expired_repo.fail_task(
            task.task_id,
            claimed.lease_token,
            retryable=False,
            error_category="late_worker",
        ) is None
        assert session.get(AgentTask, task.task_id).status == "running"


def test_heartbeat_extends_lease_and_retryable_failure_uses_exponential_backoff() -> None:
    now = datetime(2026, 7, 28, tzinfo=timezone.utc)
    session_factory, repository_for = _repository(now)
    with session_factory() as session:
        repo = repository_for(session)
        task = repo.enqueue_task(_session(repo), "diagnosis", "diagnose", {}, "task:1", max_attempts=2)
        claimed = repo.claim_task(task.task_id, lease_seconds=60)

        assert claimed is not None
        assert repo.heartbeat_task(task.task_id, claimed.lease_token, lease_seconds=300) is True
        retried = repo.fail_task(task.task_id, claimed.lease_token, retryable=True, error_category="upstream_timeout")
        assert retried is not None
        assert retried.status == "retryable"
        assert retried.next_attempt_at is not None
        assert retried.next_attempt_at.replace(tzinfo=timezone.utc) == now + timedelta(seconds=2)
        assert repo.claim_task(task.task_id, lease_seconds=60) is None
        later_repo = AgentRuntimeRepository(session, now=lambda: now + timedelta(seconds=2))
        claimed_again = later_repo.claim_task(task.task_id, lease_seconds=60)
        assert claimed_again is not None
        assert claimed_again.attempts == 2
        assert session.get(AgentSession, task.session_id).status == "running"


def test_retryable_failure_clears_prior_publication_claim() -> None:
    now = datetime(2026, 7, 28, tzinfo=timezone.utc)
    session_factory, repository_for = _repository(now)
    with session_factory() as session:
        repo = repository_for(session)
        task = repo.enqueue_task(_session(repo), "diagnosis", "diagnose", {}, "task:published")
        task.last_enqueued_at = now
        session.commit()
        claimed = repo.claim_task(task.task_id)

        assert claimed is not None
        retried = repo.fail_task(task.task_id, claimed.lease_token, retryable=True, error_category="TimeoutError")

        assert retried is not None
        assert retried.status == "retryable"
        assert retried.last_enqueued_at is None


def test_max_attempts_turns_retryable_failure_into_terminal_failure() -> None:
    now = datetime(2026, 7, 28, tzinfo=timezone.utc)
    session_factory, repository_for = _repository(now)
    with session_factory() as session:
        repo = repository_for(session)
        task = repo.enqueue_task(_session(repo), "diagnosis", "diagnose", {}, "task:1", max_attempts=1)
        claimed = repo.claim_task(task.task_id)

        assert claimed is not None
        failed = repo.fail_task(task.task_id, claimed.lease_token, retryable=True, error_category="upstream_timeout")
        assert failed is not None
        assert failed.status == "failed"
        assert failed.error_category == "upstream_timeout"
        assert session.get(AgentSession, task.session_id).status == "failed"


def test_cancel_session_closes_waiting_external_step() -> None:
    now = datetime(2026, 7, 28, tzinfo=timezone.utc)
    session_factory, repository_for = _repository(now)
    with session_factory() as session:
        repo = repository_for(session)
        task = repo.enqueue_task(_session(repo), "observation", "observe", {}, "task:waiting")
        claimed = repo.claim_task(task.task_id)
        assert claimed is not None
        assert repo.defer_task(task.task_id, claimed.lease_token, {"run_id": "run_1"})
        session.add(
            CollectionJob(
                job_id="job_cancel_waiting",
                name="cancel waiting",
                asset_ids=[],
                template_id="linux_basic_collect",
                schedule="manual",
            )
        )
        session.add(
            CollectionRun(
                run_id="run_cancel_waiting",
                job_id="job_cancel_waiting",
                status="queued",
                trigger_source="agent",
                agent_task_id=task.task_id,
                agent_event_id="agevt_cancel_waiting",
            )
        )
        session.commit()

        cancelled = repo.cancel_session(task.session_id)

        assert cancelled is not None
        assert session.get(AgentTask, task.task_id).status == "cancelled"
        step = session.scalar(select(AgentStep).where(AgentStep.task_id == task.task_id))
        assert step is not None
        assert step.status == "cancelled"
        assert step.ended_at is not None
        run = session.get(CollectionRun, "run_cancel_waiting")
        assert run is not None
        assert run.status == "failed"
        assert run.error_summary == "AgentSessionCancelled"
        assert run.agent_event_published_at is not None


def test_cancel_session_marks_unpublished_terminal_run_with_cancel_event() -> None:
    now = datetime(2026, 7, 28, tzinfo=timezone.utc)
    session_factory, repository_for = _repository(now)
    with session_factory() as session:
        repo = repository_for(session)
        task = repo.enqueue_task(_session(repo), "observation", "observe", {}, "task:terminal-cancel")
        claimed = repo.claim_task(task.task_id)
        assert claimed is not None
        assert repo.defer_task(task.task_id, claimed.lease_token, {"run_id": "run_terminal_cancel"})
        session.add(
            CollectionJob(
                job_id="job_terminal_cancel",
                name="terminal cancel",
                asset_ids=[],
                template_id="linux_basic_collect",
                schedule="manual",
            )
        )
        session.add(
            CollectionRun(
                run_id="run_terminal_cancel",
                job_id="job_terminal_cancel",
                status="success",
                trigger_source="agent",
                agent_task_id=task.task_id,
                agent_event_id="agevt_terminal_cancel",
            )
        )
        session.commit()

        repo.cancel_session(task.session_id)

        run = session.get(CollectionRun, "run_terminal_cancel")
        assert run.status == "success"
        assert run.agent_event_published_at is not None
        event = session.get(AgentEvent, "agevt_terminal_cancel")
        assert event is not None
        assert event.event_type == "observation.cancelled"


def test_claim_task_terminally_fails_exhausted_task() -> None:
    now = datetime(2026, 7, 28, tzinfo=timezone.utc)
    session_factory, repository_for = _repository(now)
    with session_factory() as session:
        repo = repository_for(session)
        task = repo.enqueue_task(_session(repo), "observation", "observe", {}, "task:exhausted", max_attempts=1)
        claimed = repo.claim_task(task.task_id)
        assert claimed is not None
        task.status = "retryable"
        task.attempts = 1
        task.next_attempt_at = now
        task.lease_token = None
        task.lease_expires_at = None
        session.add(
            CollectionJob(
                job_id="job_exhausted",
                name="exhausted",
                asset_ids=[],
                template_id="linux_basic_collect",
                schedule="manual",
            )
        )
        session.add(
            CollectionRun(
                run_id="run_exhausted",
                job_id="job_exhausted",
                status="queued",
                trigger_source="agent",
                agent_task_id=task.task_id,
                agent_event_id="agevt_run_exhausted",
            )
        )
        session.commit()

        assert repo.claim_task(task.task_id) is None
        exhausted = session.get(AgentTask, task.task_id)
        assert exhausted is not None
        assert exhausted.status == "failed"
        assert exhausted.next_attempt_at is None
        assert session.get(AgentSession, task.session_id).status == "failed"
        step = session.scalar(select(AgentStep).where(AgentStep.task_id == task.task_id))
        assert step is not None
        assert step.status == "failed"
        assert session.get(CollectionRun, "run_exhausted").status == "failed"
        event = session.scalar(
            select(AgentEvent).where(
                AgentEvent.causation_id == task.task_id,
                AgentEvent.event_type == "observation.failed",
            )
        )
        assert event is not None
        assert event.event_id == session.get(CollectionRun, "run_exhausted").agent_event_id


def test_session_version_compare_and_set_rejects_stale_writer() -> None:
    now = datetime(2026, 7, 28, tzinfo=timezone.utc)
    session_factory, repository_for = _repository(now)
    with session_factory() as session:
        repo = repository_for(session)
        session_id = _session(repo)

        assert repo.update_session_status(session_id, "running", expected_version=1) is not None
        assert repo.update_session_status(session_id, "completed", expected_version=1) is None
        assert repo.update_session_status(session_id, "completed", expected_version=2) is not None


def test_append_event_assigns_sequence_and_replays_same_event_once() -> None:
    now = datetime(2026, 7, 28, tzinfo=timezone.utc)
    session_factory, repository_for = _repository(now)
    with session_factory() as session:
        repo = repository_for(session)
        session_id = _session(repo)
        first = repo.append_event(
            AgentEventEnvelope(
                event_id="agevt_1",
                session_id=session_id,
                event_type="session.created",
                producer="supervisor",
                correlation_id="inc_1",
            )
        )
        replay = repo.append_event(
            AgentEventEnvelope(
                event_id="agevt_1",
                session_id=session_id,
                event_type="session.created",
                producer="supervisor",
                correlation_id="inc_1",
            )
        )
        second = repo.append_event(
            AgentEventEnvelope(
                event_id="agevt_2",
                session_id=session_id,
                event_type="task.queued",
                producer="supervisor",
                correlation_id="inc_1",
                causation_id="agtask_1",
            )
        )

        assert (first.sequence, replay.sequence, second.sequence) == (1, 1, 2)
        assert session.query(AgentEvent).count() == 2
