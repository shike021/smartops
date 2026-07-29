from __future__ import annotations

from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from center.backend.app.agents.tool_registry import ToolExecutionError, ToolPolicyError, ToolRegistry
from center.backend.app.agents.tools import ToolDefinition, ToolExecutionContext, ToolResult
from center.backend.app.db.session import create_sqlite_memory_session_factory, initialize_database
from center.backend.app.models import AgentSession, AgentStep, AgentTask, AgentToolCall, SystemAuditLog


class _AssetInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asset_id: str


def _definition(
    *,
    name: str = "asset.read",
    risk_level: str = "R0",
    side_effect: bool = False,
    allowed_agents: frozenset[str] = frozenset({"observation"}),
    required_roles: frozenset[str] = frozenset(),
) -> ToolDefinition:
    return ToolDefinition(
        name=name,
        version="v1",
        description="测试工具",
        risk_level=risk_level,
        side_effect=side_effect,
        allowed_agents=allowed_agents,
        required_roles=required_roles,
        timeout_seconds=30,
        idempotent=True,
        audit_category="agent.tool.test",
    )


def _context(
    *,
    agent_type: str = "observation",
    actor_user_id: int | None = 1,
    actor_role: str | None = "operations_user",
    idempotency_key: str = "",
    expected_risk_level: str | None = None,
) -> ToolExecutionContext:
    return ToolExecutionContext(
        session_id="ags_tool",
        task_id="agtask_tool",
        step_id="agstep_tool",
        agent_type=agent_type,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        idempotency_key=idempotency_key,
        expected_risk_level=expected_risk_level,
    )


def _registry(session) -> ToolRegistry:
    return ToolRegistry(session)


def _seed_runtime(session) -> None:
    session.add(
        AgentSession(
            session_id="ags_tool",
            kind="manual",
            goal="测试 Tool Registry",
            trigger_source="console",
            runtime_mode="shadow",
            status="running",
        )
    )
    session.add(
        AgentTask(
            task_id="agtask_tool",
            session_id="ags_tool",
            agent_type="observation",
            objective="读取资产",
            input_refs={"asset_ref": "asset_1"},
            idempotency_key="tool-registry-task",
            status="running",
        )
    )
    session.flush()
    session.add(
        AgentStep(
            step_id="agstep_tool",
            session_id="ags_tool",
            task_id="agtask_tool",
            agent_type="observation",
            status="running",
        )
    )
    session.commit()


@pytest.fixture
def tool_session():
    engine, session_factory = create_sqlite_memory_session_factory(enforce_foreign_keys=True)
    initialize_database(engine)
    with session_factory() as session:
        _seed_runtime(session)
        yield session
    engine.dispose()


def _register(
    registry: ToolRegistry,
    definition: ToolDefinition,
    *,
    handler=lambda _context, payload: {"asset_id": payload.asset_id, "status": "healthy"},
    safe_summary=lambda output: ToolResult(status="success", output_summary=output),
) -> None:
    registry.register(
        definition,
        input_schema=_AssetInput,
        handler=handler,
        safe_summary=safe_summary,
    )


def test_unknown_tool_is_fail_closed_and_audited(tool_session) -> None:
    registry = _registry(tool_session)

    with pytest.raises(ToolPolicyError, match="not registered"):
        registry.invoke("shell.execute.v1", _context(), {"asset_id": "asset_1"})

    audits = list(tool_session.scalars(select(SystemAuditLog)))
    assert len(audits) == 1
    assert audits[0].result == "blocked"
    assert audits[0].object_id == "shell.execute.v1"
    assert audits[0].actor_id == "1"
    assert audits[0].actor_role == "operations_user"


def test_agent_role_risk_and_r3_policies_are_fail_closed(tool_session) -> None:
    registry = _registry(tool_session)
    _register(
        registry,
        _definition(
            name="playbook.execute",
            risk_level="R2",
            side_effect=True,
            allowed_agents=frozenset({"execution_verification"}),
            required_roles=frozenset({"system_admin"}),
        ),
    )
    _register(
        registry,
        _definition(
            name="playbook.forbidden",
            risk_level="R3",
            side_effect=True,
            allowed_agents=frozenset({"execution_verification"}),
            required_roles=frozenset({"system_admin"}),
        ),
    )

    with pytest.raises(ToolPolicyError, match="not allowed"):
        registry.invoke(
            "playbook.execute.v1",
            _context(agent_type="diagnosis", actor_role="system_admin", idempotency_key="action:1"),
            {"asset_id": "asset_1"},
        )
    with pytest.raises(ToolPolicyError, match="requires role"):
        registry.invoke(
            "playbook.execute.v1",
            _context(agent_type="execution_verification", actor_role="operations_user", idempotency_key="action:2"),
            {"asset_id": "asset_1"},
        )
    with pytest.raises(ToolPolicyError, match="requires role"):
        registry.invoke(
            "playbook.execute.v1",
            _context(
                agent_type="execution_verification",
                actor_user_id=None,
                actor_role="system_admin",
                idempotency_key="action:missing-actor",
            ),
            {"asset_id": "asset_1"},
        )
    with pytest.raises(ToolPolicyError, match="risk mismatch"):
        registry.invoke(
            "playbook.execute.v1",
            _context(
                agent_type="execution_verification",
                actor_role="system_admin",
                idempotency_key="action:3",
                expected_risk_level="R1",
            ),
            {"asset_id": "asset_1"},
        )
    with pytest.raises(ToolPolicyError, match="R3"):
        registry.invoke(
            "playbook.forbidden.v1",
            _context(agent_type="execution_verification", actor_role="system_admin", idempotency_key="action:4"),
            {"asset_id": "asset_1"},
        )

    calls = list(tool_session.scalars(select(AgentToolCall).order_by(AgentToolCall.created_at)))
    assert [call.status for call in calls] == ["blocked", "blocked", "blocked", "blocked", "blocked"]
    assert {call.output_summary["error_category"] for call in calls} == {
        "agent_not_allowed",
        "role_not_allowed",
        "risk_mismatch",
        "risk_r3_blocked",
    }


def test_side_effect_requires_idempotency_key_and_input_schema(tool_session) -> None:
    registry = _registry(tool_session)
    _register(
        registry,
        _definition(
            name="approval.create",
            risk_level="R1",
            side_effect=True,
            allowed_agents=frozenset({"approval"}),
            required_roles=frozenset({"operations_user", "system_admin"}),
        ),
    )

    with pytest.raises(ToolPolicyError, match="idempotency key"):
        registry.invoke(
            "approval.create.v1",
            _context(agent_type="approval"),
            {"asset_id": "asset_1"},
        )
    with pytest.raises(ToolPolicyError, match="input schema"):
        registry.invoke(
            "approval.create.v1",
            _context(agent_type="approval", idempotency_key="approval:1"),
            {"asset_id": "asset_1", "command": "rm -rf /"},
        )

    calls = list(tool_session.scalars(select(AgentToolCall).order_by(AgentToolCall.created_at)))
    assert [call.output_summary["error_category"] for call in calls] == [
        "missing_idempotency_key",
        "invalid_input",
    ]


def test_duplicate_registration_is_rejected(tool_session) -> None:
    registry = _registry(tool_session)
    definition = _definition()
    _register(registry, definition)

    with pytest.raises(ValueError, match="already registered"):
        _register(registry, definition)


def test_success_persists_only_input_hash_and_tool_safe_summary(tool_session) -> None:
    registry = _registry(tool_session)
    secret = "customer-password-must-not-persist"

    def handler(_context: ToolExecutionContext, payload: _AssetInput) -> dict[str, Any]:
        return {"asset_id": payload.asset_id, "password": secret, "raw_output": f"Authorization: Bearer {secret}"}

    def safe_summary(output: dict[str, Any]) -> ToolResult:
        return ToolResult(
            status="success",
            output_summary={"asset_id": output["asset_id"], "status": "healthy"},
            object_refs={"asset_id": output["asset_id"]},
        )

    _register(registry, _definition(), handler=handler, safe_summary=safe_summary)

    result = registry.invoke("asset.read.v1", _context(), {"asset_id": "asset_1"})

    assert result.status == "success"
    call = tool_session.scalar(select(AgentToolCall))
    assert call is not None
    assert call.status == "succeeded"
    assert len(call.input_hash) == 64
    assert call.output_summary == {"asset_id": "asset_1", "status": "healthy"}
    assert call.audit_id is not None
    audits = list(tool_session.scalars(select(SystemAuditLog)))
    assert audits[-1].actor_id == "1"
    assert audits[-1].actor_role == "operations_user"
    persisted = f"{call.input_hash} {call.output_summary} {[(audit.payload, audit.summary) for audit in audits]}"
    assert secret not in persisted


def test_handler_failure_is_audited_without_secret_error_text(tool_session) -> None:
    registry = _registry(tool_session)
    secret = "sk-handler-secret"

    def handler(_context: ToolExecutionContext, _payload: _AssetInput) -> dict[str, Any]:
        raise RuntimeError(f"Bearer {secret}")

    _register(registry, _definition(), handler=handler)

    with pytest.raises(ToolExecutionError, match="tool handler failed"):
        registry.invoke("asset.read.v1", _context(), {"asset_id": "asset_1"})

    call = tool_session.scalar(select(AgentToolCall))
    assert call is not None
    assert call.status == "failed"
    assert call.output_summary == {"error_category": "RuntimeError"}
    assert call.audit_id is not None
    audits = list(tool_session.scalars(select(SystemAuditLog)))
    persisted = f"{call.output_summary} {[(audit.payload, audit.summary) for audit in audits]}"
    assert secret not in persisted


def test_definition_rejects_r0_side_effect_and_unsafe_r2_roles() -> None:
    with pytest.raises(ValueError, match="R0"):
        _definition(side_effect=True)
    with pytest.raises(ValueError, match="R2"):
        _definition(
            risk_level="R2",
            side_effect=True,
            allowed_agents=frozenset({"execution_verification"}),
            required_roles=frozenset({"operations_user"}),
        )
