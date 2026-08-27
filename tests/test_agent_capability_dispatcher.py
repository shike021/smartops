from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from threading import Event, Thread

import pytest

from center.backend.app.agents.capabilities import (
    CapabilityDescriptor,
    CapabilityRegistry,
    CapabilityResolutionError,
)
from center.backend.app.agents.invocation import (
    AgentInvocationContext,
    AgentInvocationError,
    AgentInvocationHost,
    CapabilityCloseError,
)
from center.backend.app.agents.repository import ClaimedAgentTask
from center.backend.app.agents.runtime import (
    AgentAssemblyPlan,
    AgentDispatchResult,
    CapabilityAgentDispatcher,
)
from center.backend.app.db.session import create_sqlite_memory_session_factory, initialize_database
from agent_capability_runtime_helpers import AGENT_TYPES, build_capability_agent_dispatcher


class _Handler:
    def __init__(self, result, *, error: Exception | None = None) -> None:
        self.result = result
        self.error = error

    def run(self, task: ClaimedAgentTask):
        if self.error is not None:
            raise self.error
        return self.result


@dataclass
class _Handle:
    name: str
    value: object
    events: list[str]
    fail_close: bool = False

    def request_close(self, reason: str) -> None:
        self.events.append(f"request:{self.name}")
        if self.fail_close:
            raise RuntimeError("private close details")

    def wait_closed(self, timeout_seconds: float) -> None:
        self.events.append(f"wait:{self.name}")


@dataclass(frozen=True)
class _Provider:
    descriptor: CapabilityDescriptor
    value: object
    events: list[str]
    fail_close: bool = False

    def start(self, context, dependencies):
        self.events.append(f"start:{self.descriptor.name}")
        value = self.value(context) if callable(self.value) else self.value
        return _Handle(self.descriptor.name, value, self.events, self.fail_close)


def _task(agent_type: str = "approval") -> ClaimedAgentTask:
    now = datetime.now(timezone.utc)
    return ClaimedAgentTask(
        task_id="agtask_1",
        session_id="agsess_1",
        agent_type=agent_type,
        objective="处理审批",
        input_refs={"approval_id": "apr_1"},
        priority=100,
        attempts=1,
        step_id="agstep_1",
        lease_token="lease-secret",
        lease_expires_at=now + timedelta(minutes=1),
    )


def _context(task: ClaimedAgentTask) -> AgentInvocationContext:
    return AgentInvocationContext(
        session_id=task.session_id,
        task_id=task.task_id,
        step_id=task.step_id,
        agent_type=task.agent_type,
        runtime_mode="active",
        lease_token=task.lease_token,
        lease_expires_at=task.lease_expires_at,
        deadline_at=datetime.now(timezone.utc) + timedelta(seconds=30),
        correlation_id=task.task_id,
        causation_id=task.step_id,
        allowed_capabilities=("db", f"agent_handler:{task.agent_type}"),
    )


def _dispatcher(result=None, *, handler_error=None, fail_close=False, handler=None):
    events: list[str] = []
    handler = handler or _Handler(result or {"ok": True}, error=handler_error)
    registry = CapabilityRegistry()
    registry.register(_Provider(CapabilityDescriptor("db", "1"), object(), events))
    registry.register(
        _Provider(
            CapabilityDescriptor("agent_handler:approval", "1", ("db",)),
            handler,
            events,
            fail_close,
        )
    )
    registry.freeze()
    dispatcher = CapabilityAgentDispatcher(
        registry,
        (
            AgentAssemblyPlan(
                agent_type="approval",
                handler_capability="agent_handler:approval",
                required_capabilities=("agent_handler:approval",),
            ),
        ),
        context_factory=_context,
    )
    return dispatcher, events


def test_capability_dispatcher_closes_scope_after_waiting_result() -> None:
    dispatcher, events = _dispatcher(AgentDispatchResult.waiting_external({"approval_id": "apr_1"}))

    result = dispatcher.dispatch(_task())

    assert isinstance(result, AgentDispatchResult)
    assert result.state == "waiting_external"
    assert events[-4:] == [
        "request:agent_handler:approval",
        "request:db",
        "wait:agent_handler:approval",
        "wait:db",
    ]


def test_handler_exception_still_closes_scope_without_masking_handler_error() -> None:
    dispatcher, events = _dispatcher(handler_error=ValueError("handler failed"))

    with pytest.raises(ValueError, match="handler failed"):
        dispatcher.dispatch(_task())

    assert "wait:agent_handler:approval" in events


def test_close_failure_rejects_otherwise_successful_dispatch() -> None:
    dispatcher, _events = _dispatcher(fail_close=True)

    with pytest.raises(CapabilityCloseError) as error:
        dispatcher.dispatch(_task())

    assert error.value.category == "capability_close_failed"
    assert "private close details" not in str(error.value)


def test_unknown_agent_and_context_failure_do_not_start_capabilities() -> None:
    dispatcher, events = _dispatcher()
    with pytest.raises(LookupError, match="agent handler is not registered"):
        dispatcher.dispatch(_task("diagnosis"))
    assert events == []

    dispatcher._context_factory = lambda _task: (_ for _ in ()).throw(ValueError("bad context"))
    with pytest.raises(ValueError, match="bad context"):
        dispatcher.dispatch(_task())
    assert events == []


def test_cancel_active_notifies_running_invocation() -> None:
    started = Event()
    cancelled = Event()

    class _BlockingHandler:
        def __init__(self, cancellation) -> None:
            self.cancellation = cancellation

        def run(self, task):
            started.set()
            assert self.cancellation.wait(1)
            cancelled.set()
            return {"cancelled": True}

    dispatcher, _events = _dispatcher(handler=lambda context: _BlockingHandler(context.cancellation))
    thread = Thread(target=lambda: dispatcher.dispatch(_task()))
    thread.start()
    assert started.wait(1)

    assert dispatcher.cancel_active("agtask_1", "lease_lost") is True
    thread.join(timeout=1)

    assert cancelled.is_set()


def test_prepared_task_receives_early_cancellation_without_polluting_retry() -> None:
    cancellation_states: list[bool] = []

    class _CancellationRecordingHandler:
        def __init__(self, cancellation) -> None:
            self.cancellation = cancellation

        def run(self, task):
            cancellation_states.append(self.cancellation.cancelled)
            return {"cancelled": self.cancellation.cancelled}

    dispatcher, _events = _dispatcher(
        handler=lambda context: _CancellationRecordingHandler(context.cancellation)
    )
    dispatcher.prepare_task("agtask_1")
    assert dispatcher.cancel_active("agtask_1", "lease_lost") is False

    with pytest.raises(AgentInvocationError) as error:
        dispatcher.dispatch(_task())
    assert error.value.category == "invocation_cancelled"

    assert dispatcher.cancel_active("agtask_1", "lease_lost") is False
    second = dispatcher.dispatch(_task())
    assert second == {"cancelled": False}
    assert cancellation_states == [False]


def test_shutdown_rejects_new_dispatch() -> None:
    dispatcher, _events = _dispatcher()
    dispatcher.shutdown(1.0)

    with pytest.raises(AgentInvocationError) as error:
        dispatcher.dispatch(_task())

    assert error.value.category == "invocation_host_shutdown"


@pytest.mark.parametrize("agent_type", AGENT_TYPES)
def test_all_seven_agents_are_created_from_capability_scope(agent_type: str) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with session_factory() as session:
        dispatcher, registry = build_capability_agent_dispatcher(session)
        handler_capability = f"agent_handler:{agent_type}"
        context = AgentInvocationContext(
            session_id="agsess_assembly",
            task_id=f"agtask_{agent_type}",
            step_id="agstep_assembly",
            agent_type=agent_type,
            runtime_mode="active",
            lease_token="assembly-lease",
            lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=1),
            deadline_at=datetime.now(timezone.utc) + timedelta(seconds=30),
            correlation_id="corr_assembly",
            causation_id=None,
            allowed_capabilities=(handler_capability,),
        )

        scope = AgentInvocationHost().open(registry, context, (handler_capability,))
        try:
            handler = scope.get(handler_capability)
            assert handler.__class__.__name__.lower().startswith(agent_type.split("_")[0])
            assert dispatcher.has_handler(agent_type)  # type: ignore[arg-type]
            assert registry.resolve((handler_capability,))[-1].descriptor.name == handler_capability
        finally:
            scope.close("invocation_close", 1.0)


def test_diagnosis_missing_model_capability_fails_before_handler_start() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with session_factory() as session:
        _dispatcher_instance, registry = build_capability_agent_dispatcher(
            session,
            omit_capabilities=frozenset({"diagnosis_model_factory"}),
        )
        context = AgentInvocationContext(
            session_id="agsess_assembly",
            task_id="agtask_diagnosis",
            step_id="agstep_assembly",
            agent_type="diagnosis",
            runtime_mode="diagnosis",
            lease_token="assembly-lease",
            lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=1),
            deadline_at=datetime.now(timezone.utc) + timedelta(seconds=30),
            correlation_id="corr_assembly",
            causation_id=None,
            allowed_capabilities=("agent_handler:diagnosis",),
        )

        with pytest.raises(CapabilityResolutionError) as error:
            AgentInvocationHost().open(registry, context, ("agent_handler:diagnosis",))

        assert getattr(error.value, "category", None) == "capability_dependency_missing"
