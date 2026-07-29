from __future__ import annotations

from threading import Event, Lock, Thread
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import select

from center.backend.app.agents.tool_registry import ToolExecutionError, ToolPolicyError, ToolRegistry
from center.backend.app.agents.tools import ToolDefinition, ToolExecutionContext, ToolResult
from center.backend.app.db.session import create_engine_for_url, create_session_factory, initialize_database
from center.backend.app.models import AgentSession, AgentStep, AgentTask, AgentToolCall, SystemAuditLog, User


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
    persisted_agent_type = agent_type
    return ToolExecutionContext(
        session_id="ags_tool",
        task_id=f"agtask_{persisted_agent_type}",
        step_id=f"agstep_{persisted_agent_type}",
        agent_type=agent_type,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        idempotency_key=idempotency_key,
        expected_risk_level=expected_risk_level,
    )


def _registry(session) -> ToolRegistry:
    return ToolRegistry(session)


def _seed_runtime(session) -> None:
    session.add_all(
        [
            User(id=1, username="operator", password_hash="unused", role="operations_user", is_active=True),
            User(id=2, username="admin", password_hash="unused", role="system_admin", is_active=True),
        ]
    )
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
    for agent_type in ("observation", "diagnosis", "approval", "execution_verification"):
        session.add(
            AgentTask(
                task_id=f"agtask_{agent_type}",
                session_id="ags_tool",
                agent_type=agent_type,
                objective=f"执行 {agent_type}",
                input_refs={"asset_ref": "asset_1"},
                idempotency_key=f"tool-registry-task:{agent_type}",
                status="running",
            )
        )
        session.flush()
        session.add(
            AgentStep(
                step_id=f"agstep_{agent_type}",
                session_id="ags_tool",
                task_id=f"agtask_{agent_type}",
                agent_type=agent_type,
                status="running",
            )
        )
    session.commit()


@pytest.fixture
def tool_session(tmp_path):
    engine = create_engine_for_url(f"sqlite+pysqlite:///{tmp_path / 'tool-registry.db'}")
    initialize_database(engine)
    session_factory = create_session_factory(engine)
    with session_factory() as session:
        _seed_runtime(session)
        yield session
    engine.dispose()


def _register(
    registry: ToolRegistry,
    definition: ToolDefinition,
    *,
    handler=lambda _context, payload, _timeout_seconds: {"asset_id": payload.asset_id, "status": "healthy"},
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
    assert audits[0].actor_name == "operator"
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
            _context(
                agent_type="diagnosis",
                actor_user_id=2,
                actor_role="system_admin",
                idempotency_key="action:1",
            ),
            {"asset_id": "asset_1"},
        )
    with pytest.raises(ToolPolicyError, match="actor identity"):
        registry.invoke(
            "playbook.execute.v1",
            _context(
                agent_type="execution_verification",
                actor_user_id=1,
                actor_role="system_admin",
                idempotency_key="action:spoofed-role",
            ),
            {"asset_id": "asset_1"},
        )
    with pytest.raises(ToolPolicyError, match="requires role"):
        registry.invoke(
            "playbook.execute.v1",
            _context(agent_type="execution_verification", actor_role="operations_user", idempotency_key="action:2"),
            {"asset_id": "asset_1"},
        )
    with pytest.raises(ToolPolicyError, match="actor identity"):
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
                actor_user_id=2,
                actor_role="system_admin",
                idempotency_key="action:3",
                expected_risk_level="R1",
            ),
            {"asset_id": "asset_1"},
        )
    with pytest.raises(ToolPolicyError, match="R3"):
        registry.invoke(
            "playbook.forbidden.v1",
            _context(
                agent_type="execution_verification",
                actor_user_id=2,
                actor_role="system_admin",
                idempotency_key="action:4",
            ),
            {"asset_id": "asset_1"},
        )

    calls = list(tool_session.scalars(select(AgentToolCall).order_by(AgentToolCall.created_at)))
    assert [call.status for call in calls] == ["blocked"] * 6
    assert {call.output_summary["error_category"] for call in calls} == {
        "agent_not_allowed",
        "role_not_allowed",
        "actor_identity_invalid",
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


def test_context_must_match_persisted_running_step(tool_session) -> None:
    registry = _registry(tool_session)
    _register(registry, _definition())
    forged_context = _context().model_copy(
        update={
            "task_id": "agtask_diagnosis",
            "step_id": "agstep_diagnosis",
        }
    )

    with pytest.raises(ToolPolicyError, match="execution context"):
        registry.invoke("asset.read.v1", forged_context, {"asset_id": "asset_1"})

    call = tool_session.scalar(select(AgentToolCall))
    assert call is not None
    assert call.status == "blocked"
    assert call.output_summary == {"error_category": "execution_context_invalid"}


def test_claim_race_that_invalidates_context_is_blocked_and_audited(tool_session) -> None:
    registry = _registry(tool_session)
    definition = _definition(
        name="approval.create",
        risk_level="R1",
        side_effect=True,
        allowed_agents=frozenset({"approval"}),
        required_roles=frozenset({"operations_user", "system_admin"}),
    )
    _register(registry, definition)
    original_start_call = registry._start_call

    def invalidate_task_before_claim(definition, context, input_hash, identity):
        task = tool_session.get(AgentTask, context.task_id)
        task.status = "failed"
        tool_session.commit()
        return original_start_call(definition, context, input_hash, identity)

    registry._start_call = invalidate_task_before_claim

    with pytest.raises(ToolPolicyError, match="execution context"):
        registry.invoke(
            "approval.create.v1",
            _context(agent_type="approval", idempotency_key="approval:claim-race:1"),
            {"asset_id": "asset_1"},
        )

    call = tool_session.scalar(select(AgentToolCall))
    assert call is not None
    assert call.status == "blocked"
    assert call.output_summary == {"error_category": "execution_context_invalid"}
    audit = tool_session.get(SystemAuditLog, call.audit_id)
    assert audit is not None
    assert audit.result == "blocked"


@pytest.mark.parametrize(("object_type", "terminal_status"), [("task", "failed"), ("session", "cancelled")])
def test_terminal_task_or_session_cannot_invoke_tool(tool_session, object_type, terminal_status) -> None:
    registry = _registry(tool_session)
    _register(registry, _definition())
    if object_type == "task":
        tool_session.get(AgentTask, "agtask_observation").status = terminal_status
    else:
        tool_session.get(AgentSession, "ags_tool").status = terminal_status
    tool_session.commit()

    with pytest.raises(ToolPolicyError, match="execution context"):
        registry.invoke("asset.read.v1", _context(), {"asset_id": "asset_1"})


def test_missing_step_is_still_audited(tool_session) -> None:
    registry = _registry(tool_session)
    _register(registry, _definition())
    missing = _context().model_copy(update={"task_id": "agtask_missing", "step_id": "agstep_missing"})

    with pytest.raises(ToolPolicyError, match="execution context"):
        registry.invoke("asset.read.v1", missing, {"asset_id": "asset_1"})

    audit = tool_session.scalar(select(SystemAuditLog).order_by(SystemAuditLog.audit_id.desc()))
    assert audit is not None
    assert audit.result == "blocked"
    assert audit.object_id == "agstep_missing"
    assert audit.actor_name == "operator"
    assert audit.actor_role == "operations_user"


def test_side_effect_idempotency_key_replays_once_and_rejects_conflicts(tool_session) -> None:
    registry = _registry(tool_session)
    calls = 0

    def handler(_context, payload, timeout_seconds):
        nonlocal calls
        calls += 1
        assert timeout_seconds == 30
        return {"asset_id": payload.asset_id, "status": "created"}

    _register(
        registry,
        _definition(
            name="approval.create",
            risk_level="R1",
            side_effect=True,
            allowed_agents=frozenset({"approval"}),
            required_roles=frozenset({"operations_user", "system_admin"}),
        ),
        handler=handler,
        safe_summary=lambda output: ToolResult(
            status="success",
            output_summary={"status": output["status"]},
            object_refs={"asset_id": output["asset_id"]},
        ),
    )
    context = _context(agent_type="approval", idempotency_key="approval:create:1")

    first = registry.invoke("approval.create.v1", context, {"asset_id": "asset_1"})
    replay = registry.invoke("approval.create.v1", context, {"asset_id": "asset_1"})
    with pytest.raises(ToolPolicyError, match="idempotency conflict"):
        registry.invoke("approval.create.v1", context, {"asset_id": "asset_2"})

    assert first == replay
    assert calls == 1
    persisted = list(tool_session.scalars(select(AgentToolCall)))
    assert len(persisted) == 1
    assert persisted[0].idempotency_key == "approval:create:1"


def test_concurrent_side_effect_delivery_executes_handler_once(tool_session) -> None:
    session_factory = create_session_factory(tool_session.get_bind())
    handler_started = Event()
    release_handler = Event()
    lock = Lock()
    handler_calls = 0
    outcomes: list[str] = []

    def handler(_context, payload, _timeout_seconds):
        nonlocal handler_calls
        with lock:
            handler_calls += 1
        handler_started.set()
        assert release_handler.wait(timeout=2)
        return {"asset_id": payload.asset_id, "status": "created"}

    def invoke(first: bool) -> None:
        if not first:
            assert handler_started.wait(timeout=2)
        try:
            with session_factory() as business_session:
                registry = _registry(business_session)
                _register(
                    registry,
                    _definition(
                        name="approval.create",
                        risk_level="R1",
                        side_effect=True,
                        allowed_agents=frozenset({"approval"}),
                        required_roles=frozenset({"operations_user", "system_admin"}),
                    ),
                    handler=handler,
                )
                registry.invoke(
                    "approval.create.v1",
                    _context(agent_type="approval", idempotency_key="approval:concurrent:1"),
                    {"asset_id": "asset_1"},
                )
                outcomes.append("success")
        except ToolPolicyError as exc:
            outcomes.append(exc.category)
        finally:
            if not first:
                release_handler.set()

    first_thread = Thread(target=invoke, args=(True,))
    second_thread = Thread(target=invoke, args=(False,))
    first_thread.start()
    second_thread.start()
    first_thread.join(timeout=3)
    second_thread.join(timeout=3)

    assert not first_thread.is_alive()
    assert not second_thread.is_alive()
    assert handler_calls == 1
    assert sorted(outcomes) == ["idempotency_in_progress", "success"]
    assert len(list(tool_session.scalars(select(AgentToolCall)))) == 1


def test_registry_does_not_commit_callers_pending_business_transaction(tool_session) -> None:
    registry = _registry(tool_session)
    _register(registry, _definition())
    tool_session.add(
        User(id=99, username="pending-user", password_hash="unused", role="operations_user", is_active=True)
    )

    registry.invoke("asset.read.v1", _context(), {"asset_id": "asset_1"})

    with create_session_factory(tool_session.get_bind())() as verification_session:
        assert verification_session.get(User, 99) is None
    tool_session.rollback()


def test_duplicate_registration_is_rejected(tool_session) -> None:
    registry = _registry(tool_session)
    definition = _definition()
    _register(registry, definition)

    with pytest.raises(ValueError, match="already registered"):
        _register(registry, definition)


def test_success_persists_only_input_hash_and_tool_safe_summary(tool_session) -> None:
    registry = _registry(tool_session)
    secret = "customer-password-must-not-persist"

    def handler(
        _context: ToolExecutionContext,
        payload: _AssetInput,
        timeout_seconds: int,
    ) -> dict[str, Any]:
        assert timeout_seconds == 30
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
    assert call.output_summary == {
        "asset_id": "asset_1",
        "status": "healthy",
        "_object_refs": {"asset_id": "asset_1"},
    }
    assert call.audit_id is not None
    audits = list(tool_session.scalars(select(SystemAuditLog)))
    assert audits[-1].actor_id == "1"
    assert audits[-1].actor_name == "operator"
    assert audits[-1].actor_role == "operations_user"
    persisted = f"{call.input_hash} {call.output_summary} {[(audit.payload, audit.summary) for audit in audits]}"
    assert secret not in persisted


def test_handler_failure_is_audited_without_secret_error_text(tool_session) -> None:
    registry = _registry(tool_session)
    secret = "sk-handler-secret"

    def handler(
        _context: ToolExecutionContext,
        _payload: _AssetInput,
        _timeout_seconds: int,
    ) -> dict[str, Any]:
        tool_session.add(
            User(id=98, username="failed-handler-user", password_hash="unused", role="operations_user", is_active=True)
        )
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
    assert tool_session.get(User, 98) is None


@pytest.mark.parametrize("status", ["failed", "blocked"])
def test_non_success_result_rolls_back_handler_business_changes(tool_session, status) -> None:
    registry = _registry(tool_session)

    def handler(_context, _payload, _timeout_seconds):
        tool_session.add(
            User(id=97, username="partial-user", password_hash="unused", role="operations_user", is_active=True)
        )
        return {"status": status}

    _register(
        registry,
        _definition(),
        handler=handler,
        safe_summary=lambda output: ToolResult(
            status=output["status"],
            output_summary={"status": output["status"]},
            error_category="ToolRejected",
        ),
    )

    result = registry.invoke("asset.read.v1", _context(), {"asset_id": "asset_1"})

    assert result.status == status
    tool_session.commit()
    assert tool_session.get(User, 97) is None


def test_safe_summary_rejects_secret_values_and_records_only_category(tool_session) -> None:
    registry = _registry(tool_session)
    secret = "should-not-persist"

    def unsafe_summary(_output):
        return ToolResult(
            status="success",
            output_summary={"details": f"Bearer {secret}"},
        )

    _register(registry, _definition(), safe_summary=unsafe_summary)

    with pytest.raises(ToolExecutionError, match="tool handler failed"):
        registry.invoke("asset.read.v1", _context(), {"asset_id": "asset_1"})

    call = tool_session.scalar(select(AgentToolCall))
    assert call is not None
    assert call.status == "failed"
    assert call.output_summary == {"error_category": "ValidationError"}
    assert secret not in str(call.output_summary)


@pytest.mark.parametrize(
    "unsafe_value",
    [
        ("safe", "Bearer tuple-secret"),
        {"Bearer key-secret": "safe"},
        "rm -rf /",
        "curl https://example.test/secret",
        "执行命令: rm -rf /",
    ],
)
def test_safe_summary_revalidates_constructed_results_and_nested_values(tool_session, unsafe_value) -> None:
    registry = _registry(tool_session)
    _register(
        registry,
        _definition(),
        safe_summary=lambda _output: ToolResult.model_construct(
            status="success",
            output_summary={"details": unsafe_value},
            object_refs={},
            error_category=None,
        ),
    )

    with pytest.raises(ToolExecutionError, match="tool handler failed"):
        registry.invoke("asset.read.v1", _context(), {"asset_id": "asset_1"})

    call = tool_session.scalar(select(AgentToolCall))
    assert call.output_summary == {"error_category": "ValidationError"}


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
    with pytest.raises(ValueError, match="R1"):
        _definition(
            risk_level="R1",
            side_effect=True,
            allowed_agents=frozenset({"approval"}),
            required_roles=frozenset(),
        )
    with pytest.raises(ValueError, match="idempotent"):
        ToolDefinition(
            name="approval.create",
            version="v1",
            description="测试工具",
            risk_level="R1",
            side_effect=True,
            allowed_agents=frozenset({"approval"}),
            required_roles=frozenset({"operations_user", "system_admin"}),
            timeout_seconds=30,
            idempotent=False,
            audit_category="agent.tool.test",
        )


def test_failed_or_blocked_tool_result_requires_error_category() -> None:
    with pytest.raises(ValidationError, match="error_category"):
        ToolResult(status="failed", output_summary={})
