from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from center.backend.app import main as center_main
from center.backend.app.agents.mcp_adapter import MCPBoundContext
from center.backend.app.agents.mcp_capability import issue_mcp_capability
from center.backend.app.db.session import (
    create_sqlite_memory_session_factory,
    get_session,
    initialize_database,
)
from center.backend.app.models import ExecutionGrant, ExecutionPlanSnapshot, ExecutionTask


def test_center_http_mcp_requires_capability_and_exposes_only_granted_tools() -> None:
    engine, factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with factory() as session:
        session.add(
            ExecutionTask(
                execution_task_id="optask_mcp_http",
                idempotency_key="mcp-http-test",
                description="查看磁盘使用量",
                status="execution_queued",
                current_phase="execution",
                active_plan_id="plan_mcp_http",
            )
        )
        session.add(
            ExecutionPlanSnapshot(
                plan_id="plan_mcp_http",
                execution_task_id="optask_mcp_http",
                plan_version=1,
                plan_hash="a" * 64,
                objective="查看磁盘使用量",
                asset_ids=[],
                steps=[],
                tool_intents=[],
                command_scope={},
                required_privilege="read",
                expected_results=[],
                verification_rules=[],
                stop_conditions=[],
                context_hash="b" * 64,
            )
        )
        session.add(
            ExecutionGrant(
                grant_id="grant_mcp_http",
                execution_task_id="optask_mcp_http",
                plan_id="plan_mcp_http",
                plan_hash="a" * 64,
                asset_ids=[],
                allowed_tools=["execution.verify.v1"],
                allowed_commands=[],
                allowed_paths=[],
                allowed_network_targets=[],
                max_privilege="read",
                max_tool_calls=2,
                timeout_seconds=60,
                expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
                issued_by="test",
                grant_hash="c" * 64,
                status="active",
            )
        )
        session.commit()

    def override_session() -> Iterator[Session]:
        with factory() as session:
            yield session

    center_main.app.dependency_overrides[get_session] = override_session
    token = issue_mcp_capability(
        MCPBoundContext(
            session_id="ags_mcp_http",
            task_id="agtask_mcp_http",
            execution_task_id="optask_mcp_http",
            plan_id="plan_mcp_http",
            grant_id="grant_mcp_http",
        )
    )
    client = TestClient(center_main.app)
    try:
        assert client.post(
            "/api/internal/codex-mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        ).status_code == 401

        headers = {"Authorization": f"Bearer {token}"}
        initialized = client.post(
            "/api/internal/codex-mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26"},
            },
        )
        assert initialized.status_code == 200
        assert initialized.json()["result"]["protocolVersion"] == "2025-03-26"
        assert initialized.json()["result"]["capabilities"] == {
            "tools": {"listChanged": False}
        }
        assert initialized.headers["mcp-session-id"] == "agtask_mcp_http"

        listed = client.post(
            "/api/internal/codex-mcp",
            headers=headers,
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        )
        assert [item["name"] for item in listed.json()["result"]["tools"]] == [
            "execution_verify_v1"
        ]
        resources = client.post(
            "/api/internal/codex-mcp",
            headers=headers,
            json={"jsonrpc": "2.0", "id": 3, "method": "resources/list", "params": {}},
        )
        assert resources.json()["result"] == {"resources": []}
        rejected = client.post(
            "/api/internal/codex-mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "shell", "arguments": {}},
            },
        )
        assert rejected.json()["error"]["message"] == "SmartOps MCP request rejected"
    finally:
        center_main.app.dependency_overrides.clear()
