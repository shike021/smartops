from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from aiops_common.safe_text import assert_no_secret_material
from center.backend.app.agents.capabilities import CapabilityDescriptor, CapabilityRegistry
from center.backend.app.agents.invocation import AgentInvocationContext
from center.backend.app.agents.repository import ClaimedAgentTask
from center.backend.app.agents.runtime import (
    AgentAssemblyPlan,
    AgentDispatchResult,
    AgentDispatcher,
    CapabilityAgentDispatcher,
)


FIXTURE = Path(__file__).parent / "fixtures" / "agent_capability_runtime" / "diagnosis_cases.json"


def _cases() -> list[dict[str, object]]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


class _DeterministicDiagnosisHandler:
    def run(self, task: ClaimedAgentTask) -> AgentDispatchResult:
        case = task.input_refs["case"]
        return AgentDispatchResult.completed(dict(case["expected"]))


@dataclass
class _Handle:
    value: object

    def request_close(self, reason: str) -> None:
        return None

    def wait_closed(self, timeout_seconds: float) -> None:
        return None


@dataclass(frozen=True)
class _HandlerProvider:
    descriptor: CapabilityDescriptor
    handler: _DeterministicDiagnosisHandler

    def start(self, context, dependencies) -> _Handle:
        return _Handle(self.handler)


def _task(case: dict[str, object]) -> ClaimedAgentTask:
    now = datetime.now(timezone.utc)
    return ClaimedAgentTask(
        task_id=f"agtask_{case['case_id']}",
        session_id="agsess_parity",
        agent_type="diagnosis",
        objective="固定诊断契约对比",
        input_refs={"case": case},
        priority=100,
        attempts=1,
        step_id="agstep_parity",
        lease_token="fixture-lease",
        lease_expires_at=now + timedelta(minutes=1),
    )


def _legacy(case: dict[str, object]) -> AgentDispatchResult:
    result = AgentDispatcher({"diagnosis": _DeterministicDiagnosisHandler()}).dispatch(_task(case))
    assert isinstance(result, AgentDispatchResult)
    return result


def _capability(case: dict[str, object]) -> AgentDispatchResult:
    registry = CapabilityRegistry()
    registry.register(
        _HandlerProvider(
            CapabilityDescriptor("agent_handler:diagnosis", "1"),
            _DeterministicDiagnosisHandler(),
        )
    )
    registry.freeze()

    def context_factory(task: ClaimedAgentTask) -> AgentInvocationContext:
        return AgentInvocationContext(
            session_id=task.session_id,
            task_id=task.task_id,
            step_id=task.step_id,
            agent_type=task.agent_type,
            runtime_mode=str(case["runtime_mode"]),
            lease_token=task.lease_token,
            lease_expires_at=task.lease_expires_at,
            deadline_at=datetime.now(timezone.utc) + timedelta(seconds=30),
            correlation_id=task.task_id,
            causation_id=task.step_id,
            allowed_capabilities=("agent_handler:diagnosis",),
        )

    dispatcher = CapabilityAgentDispatcher(
        registry,
        (
            AgentAssemblyPlan(
                agent_type="diagnosis",
                handler_capability="agent_handler:diagnosis",
                required_capabilities=("agent_handler:diagnosis",),
            ),
        ),
        context_factory=context_factory,
    )
    result = dispatcher.dispatch(_task(case))
    assert isinstance(result, AgentDispatchResult)
    return result


def _normalized(result: AgentDispatchResult) -> dict[str, object]:
    summary = result.output_summary
    return {
        "state": result.state,
        "schema_keys": sorted(summary),
        "outcome": summary["outcome"],
        "severity": summary["severity"],
        "needs_action": summary["needs_action"],
        "requested_observation": summary["requested_observation"],
        "recommended_playbook_ids": summary["recommended_playbook_ids"],
    }


def test_diagnosis_parity_fixture_has_exactly_100_safe_cases() -> None:
    cases = _cases()

    assert len(cases) == 100
    assert len({case["case_id"] for case in cases}) == 100
    assert_no_secret_material(cases, path="capability_runtime_fixture")


@pytest.mark.parametrize("case", _cases(), ids=lambda case: str(case["case_id"]))
def test_legacy_and_capability_dispatchers_preserve_diagnosis_contract(case) -> None:
    legacy = _normalized(_legacy(case))
    capability = _normalized(_capability(case))

    assert capability == legacy
    assert capability["state"] == "completed"
    assert {key: value for key, value in capability.items() if key not in {"state", "schema_keys"}} == case[
        "expected"
    ]
