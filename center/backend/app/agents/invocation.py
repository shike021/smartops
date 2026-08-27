from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from threading import Event, Lock
from time import monotonic
from types import MappingProxyType
from typing import Literal

from center.backend.app.agents.capabilities import CapabilityHandle, CapabilityRegistry


CancellationReason = Literal[
    "user_cancelled",
    "lease_lost",
    "deadline_exceeded",
    "worker_shutdown",
    "provider_start_failed",
    "invocation_close",
]
_CANCELLATION_REASONS = {
    "user_cancelled",
    "lease_lost",
    "deadline_exceeded",
    "worker_shutdown",
    "provider_start_failed",
    "invocation_close",
}


class AgentInvocationError(RuntimeError):
    def __init__(self, category: str, message: str) -> None:
        super().__init__(message)
        self.category = category


class CapabilityStartupError(AgentInvocationError):
    pass


class CapabilityCloseError(AgentInvocationError):
    pass


class CancellationToken:
    def __init__(self) -> None:
        self._event = Event()
        self._lock = Lock()
        self._reason: CancellationReason | None = None

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    @property
    def reason(self) -> CancellationReason | None:
        with self._lock:
            return self._reason

    def cancel(self, reason: CancellationReason) -> bool:
        if reason not in _CANCELLATION_REASONS:
            raise ValueError("取消原因无效")
        with self._lock:
            if self._reason is not None:
                return False
            self._reason = reason
            self._event.set()
            return True

    def wait(self, timeout_seconds: float | None = None) -> bool:
        return self._event.wait(timeout_seconds)


@dataclass(frozen=True)
class AgentInvocationContext:
    session_id: str
    task_id: str
    step_id: str | None
    agent_type: str
    runtime_mode: str
    lease_token: str = field(repr=False)
    lease_expires_at: datetime
    deadline_at: datetime | None
    correlation_id: str
    causation_id: str | None
    allowed_capabilities: frozenset[str]
    cancellation: CancellationToken = field(default_factory=CancellationToken, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "allowed_capabilities", frozenset(self.allowed_capabilities))


class AgentInvocationScope:
    def __init__(
        self,
        context: AgentInvocationContext,
        handles: Sequence[tuple[str, CapabilityHandle]],
        values: dict[str, object],
        on_closed,
    ) -> None:
        self.context = context
        self.cancellation = context.cancellation
        self._handles = tuple(handles)
        self._values = MappingProxyType(dict(values))
        self._on_closed = on_closed
        self._close_lock = Lock()
        self._close_complete = Event()
        self._closing = False
        self._close_error: CapabilityCloseError | None = None

    def get(self, name: str) -> object:
        with self._close_lock:
            if self._closing or self._close_complete.is_set():
                raise AgentInvocationError(
                    "invocation_closed",
                    "Agent 调用已关闭",
                )
        try:
            return self._values[name]
        except KeyError:
            raise AgentInvocationError(
                "capability_not_started",
                f"能力未在当前调用中启动: {name}",
            ) from None

    def close(self, reason: CancellationReason, timeout_seconds: float) -> None:
        if timeout_seconds < 0:
            raise ValueError("关闭超时不能为负数")

        with self._close_lock:
            if self._close_complete.is_set():
                if self._close_error is not None:
                    raise self._close_error
                return
            if self._closing:
                owner = False
            else:
                self._closing = True
                owner = True

        if not owner:
            if not self._close_complete.wait(timeout_seconds):
                raise CapabilityCloseError(
                    "capability_close_timeout",
                    "等待能力关闭超时",
                )
            if self._close_error is not None:
                raise self._close_error
            return

        error: CapabilityCloseError | None = None
        try:
            self.cancellation.cancel(reason)
            effective_reason = self.cancellation.reason or reason
            failures = _close_handles(self._handles, effective_reason, timeout_seconds)
            if failures:
                error = CapabilityCloseError(
                    "capability_close_failed",
                    f"能力关闭失败: {', '.join(failures)}",
                )
        finally:
            self._close_error = error
            self._on_closed(self)
            self._close_complete.set()

        if error is not None:
            raise error


class AgentInvocationHost:
    def __init__(self) -> None:
        self._lock = Lock()
        self._accepting = True
        self._scopes: dict[str, AgentInvocationScope | None] = {}
        self._startup_events: dict[str, Event] = {}

    def open(
        self,
        registry: CapabilityRegistry,
        context: AgentInvocationContext,
        required: Sequence[str],
    ) -> AgentInvocationScope:
        if context.cancellation.cancelled:
            raise AgentInvocationError(
                "invocation_cancelled",
                "Agent 调用在启动前被取消",
            )
        if context.deadline_at is not None:
            if context.deadline_at.tzinfo is None:
                raise AgentInvocationError(
                    "invocation_context_invalid",
                    "Agent 调用期限必须包含时区",
                )
            if context.deadline_at <= datetime.now(context.deadline_at.tzinfo):
                context.cancellation.cancel("deadline_exceeded")
                raise AgentInvocationError(
                    "invocation_deadline_exceeded",
                    "Agent 调用已超过期限",
                )
        disallowed = sorted(set(required) - set(context.allowed_capabilities))
        if disallowed:
            raise AgentInvocationError(
                "capability_not_allowed",
                f"当前 Agent 不允许使用能力: {disallowed[0]}",
            )

        with self._lock:
            if not self._accepting:
                raise AgentInvocationError(
                    "invocation_host_shutdown",
                    "Agent 调用主机已停止接收任务",
                )
            if context.task_id in self._scopes:
                raise AgentInvocationError(
                    "invocation_duplicate_task",
                    f"任务已有活动调用: {context.task_id}",
                )
            self._scopes[context.task_id] = None
            self._startup_events[context.task_id] = Event()

        try:
            providers = registry.resolve(required)
            handles: list[tuple[str, CapabilityHandle]] = []
            values: dict[str, object] = {}
            for provider in providers:
                descriptor = provider.descriptor
                dependencies = {name: values[name] for name in descriptor.dependencies}
                try:
                    handle = provider.start(context, dependencies)
                    handles.append((descriptor.name, handle))
                    value = handle.value
                except Exception:
                    context.cancellation.cancel("provider_start_failed")
                    close_failures = _close_handles(handles, "provider_start_failed", 1.0)
                    close_suffix = (
                        f"; 回滚关闭失败: {', '.join(close_failures)}"
                        if close_failures
                        else ""
                    )
                    raise CapabilityStartupError(
                        "capability_start_failed",
                        f"能力启动失败: {descriptor.name}{close_suffix}",
                    ) from None
                values[descriptor.name] = value

            scope = AgentInvocationScope(context, handles, values, self._remove_scope)
            with self._lock:
                if not self._accepting:
                    publish = False
                else:
                    self._scopes[context.task_id] = scope
                    startup_event = self._startup_events.pop(context.task_id)
                    publish = True
            if publish:
                startup_event.set()
            if not publish:
                scope.close("worker_shutdown", 1.0)
                raise AgentInvocationError(
                    "invocation_cancelled",
                    "Agent 调用在启动期间被取消",
                )
            return scope
        except Exception:
            with self._lock:
                if self._scopes.get(context.task_id) is None:
                    self._scopes.pop(context.task_id, None)
                startup_event = self._startup_events.pop(context.task_id, None)
            if startup_event is not None:
                startup_event.set()
            raise

    def cancel(self, task_id: str, reason: CancellationReason) -> bool:
        with self._lock:
            scope = self._scopes.get(task_id)
        if scope is None:
            return False
        return scope.cancellation.cancel(reason)

    def shutdown(self, timeout_seconds: float) -> None:
        deadline = monotonic() + max(0.0, timeout_seconds)
        with self._lock:
            self._accepting = False
            startup_events = tuple(self._startup_events.items())
            scopes = tuple(scope for scope in self._scopes.values() if scope is not None)

        failures: list[str] = []
        for task_id, startup_event in startup_events:
            if not startup_event.wait(max(0.0, deadline - monotonic())):
                failures.append(task_id)
        for scope in scopes:
            try:
                scope.close("worker_shutdown", max(0.0, deadline - monotonic()))
            except CapabilityCloseError:
                failures.append(scope.context.task_id)
        if failures:
            raise CapabilityCloseError(
                "invocation_shutdown_failed",
                f"Agent 调用关闭失败: {', '.join(sorted(failures))}",
            )

    def _remove_scope(self, scope: AgentInvocationScope) -> None:
        with self._lock:
            if self._scopes.get(scope.context.task_id) is scope:
                self._scopes.pop(scope.context.task_id, None)


def _close_handles(
    handles: Sequence[tuple[str, CapabilityHandle]],
    reason: CancellationReason,
    timeout_seconds: float,
) -> list[str]:
    deadline = monotonic() + max(0.0, timeout_seconds)
    failures: set[str] = set()
    reversed_handles = tuple(reversed(handles))
    for name, handle in reversed_handles:
        try:
            handle.request_close(reason)
        except Exception:
            failures.add(name)
    for name, handle in reversed_handles:
        try:
            handle.wait_closed(max(0.0, deadline - monotonic()))
        except Exception:
            failures.add(name)
    return sorted(failures)


__all__ = [
    "AgentInvocationContext",
    "AgentInvocationError",
    "AgentInvocationHost",
    "AgentInvocationScope",
    "CancellationReason",
    "CancellationToken",
    "CapabilityCloseError",
    "CapabilityStartupError",
]
