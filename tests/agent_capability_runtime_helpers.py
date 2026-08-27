from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from center.backend.app.agents.approval import ApprovalAgent
from center.backend.app.agents.capabilities import CapabilityDescriptor, CapabilityRegistry
from center.backend.app.agents.contracts import AgentType
from center.backend.app.agents.detection import DetectionAgent
from center.backend.app.agents.diagnosis import DiagnosisAgent
from center.backend.app.agents.execution import ExecutionAgent
from center.backend.app.agents.interaction import InteractionAgent
from center.backend.app.agents.invocation import AgentInvocationContext
from center.backend.app.agents.observation import ObservationAgent
from center.backend.app.agents.repository import ClaimedAgentTask
from center.backend.app.agents.runtime import AgentAssemblyPlan, CapabilityAgentDispatcher
from center.backend.app.agents.supervisor import SupervisorAgent
from center.backend.app.models import AgentSession


AGENT_TYPES: tuple[AgentType, ...] = (
    "supervisor",
    "observation",
    "detection",
    "diagnosis",
    "approval",
    "execution_verification",
    "interaction",
)


@dataclass
class _OwnedHandle:
    _value: object
    closed: bool = False

    @property
    def value(self) -> object:
        return self._value

    def request_close(self, reason: str) -> None:
        self.closed = True

    def wait_closed(self, timeout_seconds: float) -> None:
        return None


@dataclass(frozen=True)
class _FactoryProvider:
    descriptor: CapabilityDescriptor
    factory: Callable[[AgentInvocationContext, Mapping[str, object]], object]

    def start(self, context: AgentInvocationContext, dependencies: Mapping[str, object]) -> _OwnedHandle:
        return _OwnedHandle(self.factory(context, dependencies))


def build_capability_agent_dispatcher(
    session: Session,
    overrides: Mapping[str, object] | None = None,
    *,
    omit_capabilities: frozenset[str] = frozenset(),
) -> tuple[CapabilityAgentDispatcher, CapabilityRegistry]:
    """Build the seven-Agent composition root for runtime contract tests only."""

    override_values = dict(overrides or {})
    registry = CapabilityRegistry()

    def value_provider(name: str, value: object) -> None:
        if name in omit_capabilities:
            return
        selected = override_values.get(name, value)
        registry.register(
            _FactoryProvider(
                CapabilityDescriptor(name, "1"),
                lambda _context, _dependencies, selected=selected: selected,
            )
        )

    value_provider("db_session", session)
    value_provider("agent_availability", {agent_type: True for agent_type in AGENT_TYPES})
    value_provider("collection_enqueuer", lambda _run_id: None)
    value_provider("action_enqueuer", lambda _run_id: None)
    value_provider("diagnosis_model_factory", lambda _session_id: None)
    value_provider("interaction_model_factory", lambda _session_id: None)
    value_provider("channel_outbox", object())

    def handler_provider(
        agent_type: AgentType,
        dependencies: tuple[str, ...],
        factory: Callable[[Mapping[str, object]], object],
    ) -> None:
        name = f"agent_handler:{agent_type}"
        if name in omit_capabilities:
            return
        registry.register(
            _FactoryProvider(
                CapabilityDescriptor(name, "1", dependencies),
                lambda _context, resolved, factory=factory: factory(resolved),
            )
        )

    handler_provider(
        "supervisor",
        ("db_session", "agent_availability"),
        lambda deps: SupervisorAgent(
            deps["db_session"],
            diagnosis_available=lambda: bool(deps["agent_availability"]["diagnosis"]),  # type: ignore[index]
        ),
    )
    handler_provider(
        "observation",
        ("db_session", "collection_enqueuer"),
        lambda deps: ObservationAgent(
            deps["db_session"],
            enqueue_collection=deps["collection_enqueuer"],  # type: ignore[arg-type]
        ),
    )
    handler_provider(
        "detection",
        ("db_session", "agent_availability"),
        lambda deps: DetectionAgent(
            deps["db_session"],
            supervisor_enabled=lambda: bool(deps["agent_availability"]["supervisor"]),  # type: ignore[index]
        ),
    )
    handler_provider(
        "diagnosis",
        ("db_session", "diagnosis_model_factory"),
        lambda deps: DiagnosisAgent(
            deps["db_session"],
            model_client=deps["diagnosis_model_factory"],  # type: ignore[arg-type]
        ),
    )
    handler_provider(
        "approval",
        ("db_session",),
        lambda deps: ApprovalAgent(deps["db_session"]),
    )
    handler_provider(
        "execution_verification",
        ("db_session", "action_enqueuer"),
        lambda deps: ExecutionAgent(
            deps["db_session"],
            action_enqueuer=deps["action_enqueuer"],
        ),
    )
    handler_provider(
        "interaction",
        ("db_session", "interaction_model_factory", "channel_outbox"),
        lambda deps: _build_interaction_agent(deps),
    )
    registry.freeze()

    plans = tuple(
        AgentAssemblyPlan(
            agent_type=agent_type,
            handler_capability=f"agent_handler:{agent_type}",
            required_capabilities=(f"agent_handler:{agent_type}",),
        )
        for agent_type in AGENT_TYPES
    )

    def context_factory(task: ClaimedAgentTask) -> AgentInvocationContext:
        runtime_session = session.get(AgentSession, task.session_id)
        runtime_mode = runtime_session.runtime_mode if runtime_session is not None else "diagnosis"
        return AgentInvocationContext(
            session_id=task.session_id,
            task_id=task.task_id,
            step_id=task.step_id,
            agent_type=task.agent_type,
            runtime_mode=runtime_mode,
            lease_token=task.lease_token,
            lease_expires_at=task.lease_expires_at,
            deadline_at=datetime.now(timezone.utc) + timedelta(seconds=90),
            correlation_id=task.task_id,
            causation_id=task.step_id,
            allowed_capabilities=(f"agent_handler:{task.agent_type}",),
        )

    return (
        CapabilityAgentDispatcher(registry, plans, context_factory=context_factory),
        registry,
    )


def _build_interaction_agent(dependencies: Mapping[str, object]) -> InteractionAgent:
    # The current Agent persists outbound messages through the DB-backed outbox.
    # Resolving channel_outbox keeps that boundary explicit in the composition plan.
    dependencies["channel_outbox"]
    return InteractionAgent(
        dependencies["db_session"],
        model_client_factory=dependencies["interaction_model_factory"],  # type: ignore[arg-type]
    )


__all__ = ["AGENT_TYPES", "build_capability_agent_dispatcher"]
