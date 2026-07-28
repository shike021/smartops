from __future__ import annotations

import os
import threading
from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import Session

from center.backend.app.agents.repository import AgentRuntimeRepository
from center.backend.app.agents.runtime import AgentDispatcher
from center.backend.app.db.session import SessionLocal

try:
    import dramatiq
    from dramatiq.brokers.redis import RedisBroker
except ModuleNotFoundError:  # pragma: no cover - unit tests do not require worker dependencies.
    dramatiq = None
    RedisBroker = None


DEFAULT_AGENT_HEARTBEAT_INTERVAL_SECONDS = 30.0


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
    heartbeat: Callable[[str, str], bool] | None = None,
    heartbeat_interval_seconds: float = DEFAULT_AGENT_HEARTBEAT_INTERVAL_SECONDS,
) -> dict[str, Any]:
    repository = AgentRuntimeRepository(session)
    claimed = repository.claim_task(task_id)
    if claimed is None:
        return {"task_id": task_id, "status": "ignored"}
    heartbeat_stop, heartbeat_thread = _start_periodic_heartbeat(
        task_id,
        claimed.lease_token,
        heartbeat,
        heartbeat_interval_seconds,
    )
    try:
        output_summary = dispatcher.dispatch(claimed)
    except Exception as exc:
        _stop_periodic_heartbeat(heartbeat_stop, heartbeat_thread)
        session.rollback()
        repository.fail_task(
            task_id,
            claimed.lease_token,
            retryable=True,
            error_category=type(exc).__name__,
        )
        raise
    _stop_periodic_heartbeat(heartbeat_stop, heartbeat_thread)
    if not repository.complete_task(task_id, claimed.lease_token, output_summary):
        raise RuntimeError(f"agent task lease was lost before completion: {task_id}")
    return {"task_id": task_id, "status": "succeeded"}


def get_agent_dispatcher() -> AgentDispatcher:
    return AgentDispatcher({})


def execute_agent_task_message(
    task_id: str,
    *,
    dispatcher: AgentDispatcher | None = None,
    session_factory: Callable[[], Session] = SessionLocal,
    heartbeat_interval_seconds: float = DEFAULT_AGENT_HEARTBEAT_INTERVAL_SECONDS,
) -> dict[str, Any]:
    with session_factory() as session:
        return run_agent_task_worker(
            session,
            task_id,
            dispatcher or get_agent_dispatcher(),
            heartbeat=lambda claimed_task_id, lease_token: _heartbeat_agent_task(
                claimed_task_id,
                lease_token,
                session_factory=session_factory,
            ),
            heartbeat_interval_seconds=heartbeat_interval_seconds,
        )


def _heartbeat_agent_task(
    task_id: str,
    lease_token: str,
    *,
    session_factory: Callable[[], Session],
) -> bool:
    with session_factory() as heartbeat_session:
        return AgentRuntimeRepository(heartbeat_session).heartbeat_task(task_id, lease_token)


def _start_periodic_heartbeat(
    task_id: str,
    lease_token: str,
    heartbeat: Callable[[str, str], bool] | None,
    interval_seconds: float,
) -> tuple[threading.Event | None, threading.Thread | None]:
    if heartbeat is None:
        return None, None
    if interval_seconds <= 0:
        raise ValueError("heartbeat interval must be greater than zero")

    stop = threading.Event()

    def send_heartbeats() -> None:
        while not stop.wait(interval_seconds):
            if not heartbeat(task_id, lease_token):
                return

    thread = threading.Thread(target=send_heartbeats, name=f"agent-heartbeat-{task_id}", daemon=True)
    thread.start()
    return stop, thread


def _stop_periodic_heartbeat(stop: threading.Event | None, thread: threading.Thread | None) -> None:
    if stop is None or thread is None:
        return
    stop.set()
    thread.join()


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
