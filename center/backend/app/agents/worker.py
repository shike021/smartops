from __future__ import annotations

import os
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from center.backend.app.agents.repository import AgentRuntimeRepository
from center.backend.app.agents.runtime import AgentDispatchResult, AgentDispatcher
from center.backend.app.db.session import SessionLocal

try:
    import dramatiq
    from dramatiq.brokers.redis import RedisBroker
except ModuleNotFoundError:  # pragma: no cover - unit tests do not require worker dependencies.
    dramatiq = None
    RedisBroker = None


DEFAULT_AGENT_HEARTBEAT_INTERVAL_SECONDS = 30.0
DEFAULT_AGENT_HEARTBEAT_CALL_TIMEOUT_SECONDS = 5.0
DEFAULT_AGENT_HEARTBEAT_SHUTDOWN_TIMEOUT_SECONDS = 35.0
HeartbeatCallback = Callable[[str, str, float], bool]


@dataclass
class _HeartbeatMonitor:
    stop: threading.Event = field(default_factory=threading.Event)
    error_category: str | None = None
    thread: threading.Thread | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def mark_failed(self, error_category: str) -> None:
        with self._lock:
            if self.error_category is None:
                self.error_category = error_category


def configure_agent_broker(
    *,
    dramatiq_module: Any | None = None,
    redis_broker_type: Any | None = None,
) -> Any | None:
    broker_module = dramatiq if dramatiq_module is None else dramatiq_module
    broker_type = RedisBroker if redis_broker_type is None else redis_broker_type
    if broker_module is None or broker_type is None:
        return None
    broker = broker_type(url=os.getenv("REDIS_URL", "redis://localhost:6379/0"))
    broker_module.set_broker(broker)
    return broker


def run_agent_task_worker(
    session: Session,
    task_id: str,
    dispatcher: AgentDispatcher,
    *,
    heartbeat: HeartbeatCallback | None = None,
    heartbeat_interval_seconds: float = DEFAULT_AGENT_HEARTBEAT_INTERVAL_SECONDS,
    heartbeat_call_timeout_seconds: float = DEFAULT_AGENT_HEARTBEAT_CALL_TIMEOUT_SECONDS,
    heartbeat_shutdown_timeout_seconds: float = DEFAULT_AGENT_HEARTBEAT_SHUTDOWN_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    if heartbeat is not None and heartbeat_interval_seconds <= 0:
        raise ValueError("heartbeat interval must be greater than zero")
    if heartbeat is not None and heartbeat_call_timeout_seconds <= 0:
        raise ValueError("heartbeat call timeout must be greater than zero")
    if heartbeat is not None and heartbeat_shutdown_timeout_seconds <= 0:
        raise ValueError("heartbeat shutdown timeout must be greater than zero")
    repository = AgentRuntimeRepository(session)
    claimed = repository.claim_task(task_id)
    if claimed is None:
        return {"task_id": task_id, "status": "ignored"}
    heartbeat_monitor = _start_periodic_heartbeat(
        task_id,
        claimed.lease_token,
        heartbeat,
        heartbeat_interval_seconds,
        heartbeat_call_timeout_seconds,
    )
    try:
        dispatch_result = dispatcher.dispatch(claimed)
    except Exception as exc:
        heartbeat_error = _stop_periodic_heartbeat(
            heartbeat_monitor,
            heartbeat_shutdown_timeout_seconds,
        )
        session.rollback()
        repository.fail_task(
            task_id,
            claimed.lease_token,
            retryable=(
                True
                if heartbeat_error is not None
                else bool(getattr(exc, "retryable", True))
            ),
            error_category=(
                heartbeat_error
                or str(getattr(exc, "category", type(exc).__name__))
            ),
        )
        raise
    heartbeat_error = _stop_periodic_heartbeat(
        heartbeat_monitor,
        heartbeat_shutdown_timeout_seconds,
    )
    if heartbeat_error is not None:
        session.rollback()
        repository.fail_task(
            task_id,
            claimed.lease_token,
            retryable=True,
            error_category=heartbeat_error,
        )
        raise RuntimeError(f"agent task heartbeat failed before completion: {task_id} ({heartbeat_error})")
    if isinstance(dispatch_result, AgentDispatchResult):
        output_summary = dispatch_result.output_summary
    else:
        output_summary = dispatch_result
    if (
        isinstance(dispatch_result, AgentDispatchResult)
        and dispatch_result.state == "waiting_external"
    ):
        if not repository.defer_task(task_id, claimed.lease_token, output_summary):
            raise RuntimeError(f"agent task lease was lost before deferral: {task_id}")
        if dispatch_result.after_state_commit is not None:
            dispatch_result.after_state_commit()
        return {"task_id": task_id, "status": "waiting_external"}
    if not repository.complete_task(task_id, claimed.lease_token, output_summary):
        raise RuntimeError(f"agent task lease was lost before completion: {task_id}")
    return {"task_id": task_id, "status": "succeeded"}


def get_agent_dispatcher(
    session: Session,
    *,
    collection_enqueuer: Callable[[str], None] | None = None,
    diagnosis_model_factory: Callable[[str], Any] | None = None,
    interaction_model_factory: Callable[[str], Any] | None = None,
    interaction_playbook_executor_factory: Callable[[dict[str, Any]], Any] | None = None,
    execution_planner_factory: Callable[[Session], Any | None] | None = None,
    execution_risk_model_factory: Callable[[str], Any] | None = None,
    agent_task_enqueuer: Callable[[str], None] | None = None,
) -> AgentDispatcher:
    from center.backend.app.agents.approval import ApprovalAgent
    from center.backend.app.agents.detection import DetectionAgent
    from center.backend.app.agents.diagnosis import DiagnosisAgent
    from center.backend.app.agents.execution import ExecutionAgent
    from center.backend.app.agents.codex_execution import CodexExecutionClient
    from center.backend.app.agents.interaction import InteractionAgent
    from center.backend.app.agents.model_factory import (
        ai_runtime_registration_enabled,
        build_diagnosis_model_client,
        build_execution_task_planner,
        build_execution_risk_model_client,
        build_interaction_model_client,
        codex_execution_enabled,
    )
    from center.backend.app.agents.observation import ObservationAgent
    from center.backend.app.agents.supervisor import SupervisorAgent
    from center.backend.app.worker.collection import enqueue_collection_run

    dispatcher = AgentDispatcher(
        {
            "approval": ApprovalAgent(
                session,
                execution_risk_model=(
                    execution_risk_model_factory
                    or build_execution_risk_model_client
                ),
                task_enqueuer=agent_task_enqueuer or enqueue_agent_task,
            ),
            "execution_verification": ExecutionAgent(
                session,
                codex_executor=(
                    CodexExecutionClient(session)
                    if ai_runtime_registration_enabled(session) and codex_execution_enabled()
                    else None
                ),
            ),
            "observation": ObservationAgent(
                session,
                enqueue_collection=collection_enqueuer or enqueue_collection_run,
            ),
            "supervisor": SupervisorAgent(
                session,
                diagnosis_available=lambda: dispatcher.has_handler("diagnosis"),
                execution_planner=(
                    execution_planner_factory(session)
                    if execution_planner_factory is not None
                    else build_execution_task_planner(session)
                ),
                task_enqueuer=agent_task_enqueuer or enqueue_agent_task,
            ),
        }
    )
    if ai_runtime_registration_enabled(session):
        dispatcher.register(
            "diagnosis",
            DiagnosisAgent(
                session,
                model_client=diagnosis_model_factory or build_diagnosis_model_client,
            ),
        )
        dispatcher.register(
            "interaction",
            InteractionAgent(
                session,
                model_client_factory=interaction_model_factory or build_interaction_model_client,
                playbook_executor_factory=interaction_playbook_executor_factory,
            ),
        )
    dispatcher.register(
        "detection",
        DetectionAgent(
            session,
            supervisor_enabled=lambda: (
                dispatcher.has_handler("supervisor") and dispatcher.has_handler("diagnosis")
            ),
        ),
    )
    return dispatcher


def execute_agent_task_message(
    task_id: str,
    *,
    dispatcher: AgentDispatcher | None = None,
    session_factory: Callable[[], Session] = SessionLocal,
    heartbeat_interval_seconds: float = DEFAULT_AGENT_HEARTBEAT_INTERVAL_SECONDS,
    heartbeat_call_timeout_seconds: float = DEFAULT_AGENT_HEARTBEAT_CALL_TIMEOUT_SECONDS,
    heartbeat_shutdown_timeout_seconds: float = DEFAULT_AGENT_HEARTBEAT_SHUTDOWN_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    with session_factory() as session:
        return run_agent_task_worker(
            session,
            task_id,
            dispatcher or get_agent_dispatcher(session),
            heartbeat=lambda claimed_task_id, lease_token, timeout_seconds: _heartbeat_agent_task(
                claimed_task_id,
                lease_token,
                session_factory=session_factory,
                timeout_seconds=timeout_seconds,
            ),
            heartbeat_interval_seconds=heartbeat_interval_seconds,
            heartbeat_call_timeout_seconds=heartbeat_call_timeout_seconds,
            heartbeat_shutdown_timeout_seconds=heartbeat_shutdown_timeout_seconds,
        )


def _heartbeat_agent_task(
    task_id: str,
    lease_token: str,
    *,
    session_factory: Callable[[], Session],
    timeout_seconds: float,
) -> bool:
    with session_factory() as heartbeat_session:
        _configure_heartbeat_database_timeout(heartbeat_session, timeout_seconds)
        return AgentRuntimeRepository(heartbeat_session).heartbeat_task(task_id, lease_token)


def _configure_heartbeat_database_timeout(session: Session, timeout_seconds: float) -> None:
    timeout_milliseconds = max(1, int(timeout_seconds * 1000))
    dialect_name = session.get_bind().dialect.name
    if dialect_name == "postgresql":
        timeout_value = f"{timeout_milliseconds}ms"
        session.execute(
            text("SELECT set_config('statement_timeout', :timeout, true)"),
            {"timeout": timeout_value},
        )
        session.execute(
            text("SELECT set_config('lock_timeout', :timeout, true)"),
            {"timeout": timeout_value},
        )
    elif dialect_name == "sqlite":
        session.execute(text(f"PRAGMA busy_timeout = {timeout_milliseconds}"))


def _start_periodic_heartbeat(
    task_id: str,
    lease_token: str,
    heartbeat: HeartbeatCallback | None,
    interval_seconds: float,
    call_timeout_seconds: float,
) -> _HeartbeatMonitor | None:
    if heartbeat is None:
        return None
    if interval_seconds <= 0:
        raise ValueError("heartbeat interval must be greater than zero")

    monitor = _HeartbeatMonitor()

    def send_heartbeats() -> None:
        while not monitor.stop.wait(interval_seconds):
            try:
                renewed = heartbeat(task_id, lease_token, call_timeout_seconds)
            except Exception:
                monitor.mark_failed("heartbeat_error")
                return
            if not renewed:
                monitor.mark_failed("heartbeat_rejected")
                return

    thread = threading.Thread(target=send_heartbeats, name=f"agent-heartbeat-{task_id}", daemon=True)
    monitor.thread = thread
    thread.start()
    return monitor


def _stop_periodic_heartbeat(
    monitor: _HeartbeatMonitor | None,
    shutdown_timeout_seconds: float,
) -> str | None:
    if monitor is None or monitor.thread is None:
        return None
    if shutdown_timeout_seconds <= 0:
        raise ValueError("heartbeat shutdown timeout must be greater than zero")
    monitor.stop.set()
    monitor.thread.join(timeout=shutdown_timeout_seconds)
    if monitor.thread.is_alive():
        monitor.mark_failed("heartbeat_shutdown_timeout")
    return monitor.error_category


def enqueue_agent_task(task_id: str) -> None:
    send = getattr(run_agent_task_message, "send", None)
    if send is None:
        raise RuntimeError("agent runtime queue is not configured")
    send(task_id)


agent_broker = configure_agent_broker()

if dramatiq is not None:
    run_agent_task_message = dramatiq.actor(
        execute_agent_task_message,
        queue_name="agent-runtime",
        max_retries=0,
    )
else:
    run_agent_task_message = execute_agent_task_message


__all__ = [
    "configure_agent_broker",
    "enqueue_agent_task",
    "execute_agent_task_message",
    "run_agent_task_message",
    "run_agent_task_worker",
]
