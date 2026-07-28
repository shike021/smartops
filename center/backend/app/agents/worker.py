from __future__ import annotations

import os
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
) -> dict[str, Any]:
    repository = AgentRuntimeRepository(session)
    claimed = repository.claim_task(task_id)
    if claimed is None:
        return {"task_id": task_id, "status": "ignored"}
    try:
        output_summary = dispatcher.dispatch(claimed)
    except Exception as exc:
        session.rollback()
        repository.fail_task(
            task_id,
            claimed.lease_token,
            retryable=True,
            error_category=type(exc).__name__,
        )
        raise
    if not repository.complete_task(task_id, claimed.lease_token, output_summary):
        raise RuntimeError(f"agent task lease was lost before completion: {task_id}")
    return {"task_id": task_id, "status": "succeeded"}


def get_agent_dispatcher() -> AgentDispatcher:
    return AgentDispatcher({})


def execute_agent_task_message(task_id: str) -> dict[str, Any]:
    with SessionLocal() as session:
        return run_agent_task_worker(session, task_id, get_agent_dispatcher())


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
