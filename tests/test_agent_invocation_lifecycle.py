from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from threading import Event, Thread

import pytest

from center.backend.app.agents.capabilities import CapabilityDescriptor, CapabilityRegistry
from center.backend.app.agents.invocation import (
    AgentInvocationContext,
    AgentInvocationError,
    AgentInvocationHost,
    CancellationToken,
    CapabilityCloseError,
    CapabilityStartupError,
)


@dataclass
class _Handle:
    name: str
    events: list[str]
    close_error: bool = False

    @property
    def value(self) -> str:
        return f"value:{self.name}"

    def request_close(self, reason: str) -> None:
        self.events.append(f"request:{self.name}:{reason}")
        if self.close_error:
            raise RuntimeError("sensitive provider details")

    def wait_closed(self, timeout_seconds: float) -> None:
        self.events.append(f"wait:{self.name}")


@dataclass(frozen=True)
class _Provider:
    descriptor: CapabilityDescriptor
    events: list[str]
    fail_start: bool = False
    close_error: bool = False

    def start(self, context, dependencies):
        self.events.append(f"start:{self.descriptor.name}")
        if self.fail_start:
            raise RuntimeError("secret-value-must-not-leak")
        return _Handle(self.descriptor.name, self.events, self.close_error)


def _context(
    *,
    task_id: str = "agtask_1",
    allowed_capabilities: tuple[str, ...] = ("handler", "db", "model"),
) -> AgentInvocationContext:
    return AgentInvocationContext(
        session_id="agsess_1",
        task_id=task_id,
        step_id="agstep_1",
        agent_type="diagnosis",
        runtime_mode="diagnosis",
        lease_token="lease-secret-value",
        lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=1),
        deadline_at=datetime.now(timezone.utc) + timedelta(seconds=30),
        correlation_id="corr_1",
        causation_id="cause_1",
        allowed_capabilities=allowed_capabilities,
    )


def _registry(
    events: list[str],
    *,
    fail_on: str | None = None,
    close_error_on: str | None = None,
) -> CapabilityRegistry:
    registry = CapabilityRegistry()
    registry.register(_Provider(CapabilityDescriptor("db", "1"), events, fail_on == "db", close_error_on == "db"))
    registry.register(
        _Provider(
            CapabilityDescriptor("model", "1", ("db",)),
            events,
            fail_on == "model",
            close_error_on == "model",
        )
    )
    registry.register(
        _Provider(
            CapabilityDescriptor("handler", "1", ("model", "db")),
            events,
            fail_on == "handler",
            close_error_on == "handler",
        )
    )
    registry.freeze()
    return registry


def test_cancellation_token_is_first_reason_wins() -> None:
    token = CancellationToken()

    assert token.cancel("lease_lost") is True
    assert token.cancel("worker_shutdown") is False
    assert token.cancelled is True
    assert token.reason == "lease_lost"
    assert token.wait(0) is True


def test_cancellation_token_rejects_unknown_reason() -> None:
    with pytest.raises(ValueError, match="取消原因无效"):
        CancellationToken().cancel("database_password")


def test_partial_start_failure_rolls_back_in_reverse_order_without_leaking_cause() -> None:
    events: list[str] = []

    with pytest.raises(CapabilityStartupError) as error:
        AgentInvocationHost().open(_registry(events, fail_on="handler"), _context(), ("handler",))

    assert error.value.category == "capability_start_failed"
    assert "handler" in str(error.value)
    assert "secret-value" not in str(error.value)
    assert events == [
        "start:db",
        "start:model",
        "start:handler",
        "request:model:provider_start_failed",
        "request:db:provider_start_failed",
        "wait:model",
        "wait:db",
    ]


def test_close_requests_all_before_waiting_in_reverse_order_and_is_idempotent() -> None:
    events: list[str] = []
    scope = AgentInvocationHost().open(_registry(events), _context(), ("handler",))

    scope.close("invocation_close", 1.0)
    scope.close("worker_shutdown", 1.0)

    assert scope.cancellation.reason == "invocation_close"
    assert events[-6:] == [
        "request:handler:invocation_close",
        "request:model:invocation_close",
        "request:db:invocation_close",
        "wait:handler",
        "wait:model",
        "wait:db",
    ]


def test_dependencies_are_values_and_scope_rejects_undeclared_access() -> None:
    events: list[str] = []
    scope = AgentInvocationHost().open(_registry(events), _context(), ("handler",))

    assert scope.get("db") == "value:db"
    assert scope.get("handler") == "value:handler"
    with pytest.raises(AgentInvocationError) as error:
        scope.get("unknown")
    assert error.value.category == "capability_not_started"
    scope.close("invocation_close", 1.0)
    with pytest.raises(AgentInvocationError) as closed_error:
        scope.get("handler")
    assert closed_error.value.category == "invocation_closed"


def test_required_capability_must_be_explicitly_allowed() -> None:
    events: list[str] = []

    with pytest.raises(AgentInvocationError) as error:
        AgentInvocationHost().open(
            _registry(events),
            _context(allowed_capabilities=("db",)),
            ("handler",),
        )

    assert error.value.category == "capability_not_allowed"
    assert events == []


def test_close_aggregates_safe_errors_after_attempting_every_handle() -> None:
    events: list[str] = []
    scope = AgentInvocationHost().open(_registry(events, close_error_on="model"), _context(), ("handler",))

    with pytest.raises(CapabilityCloseError) as error:
        scope.close("invocation_close", 1.0)

    assert error.value.category == "capability_close_failed"
    assert "model" in str(error.value)
    assert "sensitive provider details" not in str(error.value)
    assert events[-6:] == [
        "request:handler:invocation_close",
        "request:model:invocation_close",
        "request:db:invocation_close",
        "wait:handler",
        "wait:model",
        "wait:db",
    ]


def test_host_rejects_duplicate_active_task_and_accepts_after_close() -> None:
    events: list[str] = []
    host = AgentInvocationHost()
    registry = _registry(events)
    scope = host.open(registry, _context(), ("handler",))

    with pytest.raises(AgentInvocationError) as error:
        host.open(registry, _context(), ("handler",))
    assert error.value.category == "invocation_duplicate_task"

    scope.close("invocation_close", 1.0)
    replacement = host.open(registry, _context(), ("handler",))
    replacement.close("invocation_close", 1.0)


def test_host_cancel_and_shutdown_cancel_active_scopes_and_reject_new_open() -> None:
    first_events: list[str] = []
    second_events: list[str] = []
    host = AgentInvocationHost()
    first = host.open(_registry(first_events), _context(task_id="agtask_1"), ("handler",))
    second = host.open(_registry(second_events), _context(task_id="agtask_2"), ("handler",))

    assert host.cancel("agtask_1", "lease_lost") is True
    host.shutdown(1.0)

    assert first.cancellation.reason == "lease_lost"
    assert second.cancellation.reason == "worker_shutdown"
    with pytest.raises(AgentInvocationError) as error:
        host.open(_registry([]), _context(task_id="agtask_3"), ("handler",))
    assert error.value.category == "invocation_host_shutdown"


def test_context_repr_never_contains_lease_token() -> None:
    context = _context()

    assert "lease-secret-value" not in repr(context)
    assert context.allowed_capabilities == frozenset({"handler", "db", "model"})


def test_expired_deadline_rejects_open_before_starting_capabilities() -> None:
    events: list[str] = []
    context = _context()
    object.__setattr__(context, "deadline_at", datetime.now(timezone.utc) - timedelta(seconds=1))

    with pytest.raises(AgentInvocationError) as error:
        AgentInvocationHost().open(_registry(events), context, ("handler",))

    assert error.value.category == "invocation_deadline_exceeded"
    assert context.cancellation.reason == "deadline_exceeded"
    assert events == []


def test_handle_value_failure_rolls_back_the_new_handle() -> None:
    events: list[str] = []

    class _BrokenValueHandle(_Handle):
        @property
        def value(self) -> str:
            raise RuntimeError("secret from value")

    @dataclass(frozen=True)
    class _BrokenValueProvider:
        descriptor: CapabilityDescriptor = CapabilityDescriptor("broken", "1")

        def start(self, context, dependencies):
            events.append("start:broken")
            return _BrokenValueHandle("broken", events)

    registry = CapabilityRegistry()
    registry.register(_BrokenValueProvider())
    registry.freeze()
    context = _context(allowed_capabilities=("broken",))

    with pytest.raises(CapabilityStartupError) as error:
        AgentInvocationHost().open(registry, context, ("broken",))

    assert "secret from value" not in str(error.value)
    assert events == [
        "start:broken",
        "request:broken:provider_start_failed",
        "wait:broken",
    ]


def test_concurrent_close_waits_for_one_close_sequence() -> None:
    events: list[str] = []
    scope = AgentInvocationHost().open(_registry(events), _context(), ("handler",))
    finished = Event()

    def close() -> None:
        scope.close("invocation_close", 1.0)
        finished.set()

    threads = [Thread(target=close), Thread(target=close)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=1)

    assert finished.is_set()
    assert events.count("wait:handler") == 1


def test_shutdown_waits_for_inflight_startup_to_rollback() -> None:
    events: list[str] = []
    start_entered = Event()
    allow_start = Event()
    shutdown_finished = Event()
    open_errors: list[Exception] = []

    @dataclass(frozen=True)
    class _BlockingProvider:
        descriptor: CapabilityDescriptor = CapabilityDescriptor("handler", "1")

        def start(self, context, dependencies):
            events.append("start:handler")
            start_entered.set()
            assert allow_start.wait(1)
            return _Handle("handler", events)

    registry = CapabilityRegistry()
    registry.register(_BlockingProvider())
    registry.freeze()
    host = AgentInvocationHost()
    context = _context(allowed_capabilities=("handler",))

    def open_scope() -> None:
        try:
            host.open(registry, context, ("handler",))
        except Exception as exc:
            open_errors.append(exc)

    open_thread = Thread(target=open_scope)
    open_thread.start()
    assert start_entered.wait(1)

    shutdown_thread = Thread(target=lambda: (host.shutdown(1.0), shutdown_finished.set()))
    shutdown_thread.start()
    assert not shutdown_finished.wait(0.02)
    allow_start.set()
    open_thread.join(timeout=1)
    shutdown_thread.join(timeout=1)

    assert shutdown_finished.is_set()
    assert len(open_errors) == 1
    assert isinstance(open_errors[0], AgentInvocationError)
    assert open_errors[0].category == "invocation_cancelled"
    assert events[-2:] == ["request:handler:worker_shutdown", "wait:handler"]
