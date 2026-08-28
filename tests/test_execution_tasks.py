from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from aiops_common.agent_contracts import ExecutionTaskPlan
from aiops_common.license import LicenseClaims
from center.backend.app import main as center_main
from center.backend.app.db.session import (
    create_sqlite_memory_session_factory,
    get_session,
    initialize_database,
)
from center.backend.app.main import app
from center.backend.app.models import AgentTask, ApprovalRequest, Asset, ExecutionTask
from center.backend.app.analyzer.provider import AIProviderError
from center.backend.app.services.execution_tasks import ExecutionTaskError, ManagedExecutionTaskPlanner
from center.backend.app.state import state


class RecordingTaskPlanner:
    def __init__(self, result: ExecutionTaskPlan) -> None:
        self.result = result
        self.calls: list[dict[str, Any]] = []

    def plan(self, *, request_id: str, context: dict[str, Any]) -> ExecutionTaskPlan:
        self.calls.append({"request_id": request_id, "context": context})
        return self.result


def test_managed_planner_classifies_cloud_contract_mismatch() -> None:
    def rejected_transport(*_args, **_kwargs):
        raise AIProviderError("AI provider returned HTTP 422")

    planner = ManagedExecutionTaskPlanner(
        cloud_url="https://cloud.example",
        installation_token="signed-license",
        transport=rejected_transport,
    )

    with pytest.raises(ExecutionTaskError) as captured:
        planner.plan(request_id="optask_contract", context={})

    assert captured.value.status_code == 503
    assert captured.value.detail == "Cloud 托管 AI 任务规划接口版本不兼容，请升级云端授权中心后重试。"


def test_create_execution_task_matches_typed_asset_and_creates_pending_approval() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    _seed_assets(session_factory)
    planner = RecordingTaskPlanner(
        ExecutionTaskPlan(
            outcome="planned",
            asset_id="asset_caddy",
            objective="验证边缘区 Caddy 配置完整性",
            details=["读取配置状态", "运行受控配置检测", "记录验证结果"],
            playbook_id="caddy_config_test",
        )
    )
    _configure_app(session_factory, planner)

    try:
        response = TestClient(app).post(
            "/api/execution-tasks",
            json={
                "idempotency_key": "ui-task-typed-001",
                "asset_ref": "192.168.88.103",
                "description": "检查边缘入口 Caddy 配置是否正确",
            },
        )

        assert response.status_code == 201
        payload = response.json()
        assert payload["asset_id"] == "asset_caddy"
        assert payload["asset_resolution"] == "input_match"
        assert payload["playbook_id"] == "caddy_config_test"
        assert payload["status"] == "pending_approval"
        assert payload["approval_request_id"].startswith("apr_")
        assert planner.calls[0]["context"]["resolved_asset_id"] == "asset_caddy"
        assert "credentials" not in planner.calls[0]["context"]

        with session_factory() as session:
            task = session.scalar(select(ExecutionTask))
            assert task is not None
            approval = session.get(ApprovalRequest, task.approval_request_id)
            assert approval is not None
            assert approval.status == "pending"
            assert approval.params == {"asset_id": "asset_caddy"}
            assert approval.action_snapshot is not None
    finally:
        app.dependency_overrides.clear()


def test_create_execution_task_uses_ai_asset_only_when_asset_ref_is_blank() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    _seed_assets(session_factory)
    planner = RecordingTaskPlanner(
        ExecutionTaskPlan(
            outcome="planned",
            asset_id="asset_nginx_1",
            objective="验证生产区 Nginx 主站配置完整性",
            details=["读取配置状态", "运行配置检测", "形成审计结果"],
            playbook_id="nginx_config_test",
        )
    )
    _configure_app(session_factory, planner)

    try:
        client = TestClient(app)
        first = client.post(
            "/api/execution-tasks",
            json={
                "idempotency_key": "ui-task-ai-001",
                "description": "检查生产区 Nginx 主站的配置是否正确",
            },
        )
        replay = client.post(
            "/api/execution-tasks",
            json={
                "idempotency_key": "ui-task-ai-001",
                "description": "检查生产区 Nginx 主站的配置是否正确",
            },
        )

        assert first.status_code == 201
        assert replay.status_code == 200
        assert replay.json()["execution_task_id"] == first.json()["execution_task_id"]
        assert first.json()["asset_resolution"] == "ai_description"
        assert planner.calls[0]["context"]["resolved_asset_id"] is None
        assert len(planner.calls) == 1
    finally:
        app.dependency_overrides.clear()


def test_create_execution_task_rejects_ambiguous_or_unknown_typed_asset() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    _seed_assets(session_factory)
    planner = RecordingTaskPlanner(
        ExecutionTaskPlan(
            outcome="planned",
            asset_id="asset_nginx_1",
            objective="不会执行",
            details=["不会执行"],
            playbook_id="nginx_config_test",
        )
    )
    _configure_app(session_factory, planner)

    try:
        client = TestClient(app)
        ambiguous = client.post(
            "/api/execution-tasks",
            json={
                "idempotency_key": "ui-task-ambiguous-001",
                "asset_ref": "nginx",
                "description": "检查配置",
            },
        )
        unknown = client.post(
            "/api/execution-tasks",
            json={
                "idempotency_key": "ui-task-unknown-001",
                "asset_ref": "missing-host",
                "description": "检查配置",
            },
        )

        assert ambiguous.status_code == 422
        assert "匹配到多个资产" in ambiguous.json()["detail"]
        assert unknown.status_code == 422
        assert "未匹配到资产" in unknown.json()["detail"]
        assert planner.calls == []
    finally:
        app.dependency_overrides.clear()


def test_create_execution_task_rejects_secret_bearing_description() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    _seed_assets(session_factory)
    planner = RecordingTaskPlanner(
        ExecutionTaskPlan(
            outcome="planned",
            asset_id="asset_nginx_1",
            objective="不会执行",
            details=["不会执行"],
            playbook_id="nginx_config_test",
        )
    )
    _configure_app(session_factory, planner)

    try:
        response = TestClient(app).post(
            "/api/execution-tasks",
            json={
                "idempotency_key": "ui-task-secret-001",
                "description": "检查配置，password=super-secret-value",
            },
        )

        assert response.status_code == 422
        assert "疑似" in response.json()["detail"]
        assert planner.calls == []
    finally:
        app.dependency_overrides.clear()


def test_active_mode_queues_supervisor_planning_without_inline_approval() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    _seed_assets(session_factory)
    planner = RecordingTaskPlanner(
        ExecutionTaskPlan(
            outcome="planned",
            asset_id="asset_nginx_1",
            objective="验证生产区 Nginx 主站配置完整性",
            details=["读取配置状态", "运行配置检测", "形成审计结果"],
            playbook_id="nginx_config_test",
        )
    )
    _configure_app(session_factory, planner, runtime_mode="active")

    try:
        response = TestClient(app).post(
            "/api/execution-tasks",
            json={
                "idempotency_key": "ui-task-active-001",
                "description": "检查生产区 Nginx 主站的配置是否正确",
            },
        )

        assert response.status_code == 201
        with session_factory() as session:
            task = session.get(ExecutionTask, response.json()["execution_task_id"])
            assert task is not None
            assert task.agent_session_id is not None
            assert task.status == "planning_queued"
            assert task.approval_request_id is None
            agent_task = session.scalar(select(AgentTask))
            assert agent_task is not None
            assert agent_task.agent_type == "supervisor"
            assert agent_task.status == "queued"
            assert agent_task.input_refs["workflow_kind"] == "operator_execution"
    finally:
        app.dependency_overrides.clear()


def test_ping_task_uses_only_ping_playbook_and_freezes_validated_target() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    _seed_assets(session_factory)
    planner = RecordingTaskPlanner(
        ExecutionTaskPlan(
            outcome="planned",
            asset_id="asset_caddy",
            objective="检测 8.8.8.8 的网络连通性和往返延时",
            details=["在目标资产上执行受控 Ping 检测", "记录丢包率和往返延时"],
            playbook_id="host_ping_check",
        )
    )
    _configure_app(session_factory, planner)

    try:
        response = TestClient(app).post(
            "/api/execution-tasks",
            json={
                "idempotency_key": "ui-task-ping-001",
                "asset_ref": "asset_caddy",
                "description": "查下 ping 8.8.8.8 的延时多少",
            },
        )

        assert response.status_code == 201
        assert [item["playbook_id"] for item in planner.calls[0]["context"]["playbook_catalog"]] == [
            "host_ping_check"
        ]
        with session_factory() as session:
            task = session.get(ExecutionTask, response.json()["execution_task_id"])
            assert task is not None
            approval = session.get(ApprovalRequest, task.approval_request_id)
            assert approval is not None
            assert approval.params == {"asset_id": "asset_caddy", "target": "8.8.8.8"}
            assert approval.action_snapshot["validated_params"] == {
                "asset_id": "asset_caddy",
                "target": "8.8.8.8",
            }
    finally:
        app.dependency_overrides.clear()


def test_unsupported_task_is_recorded_without_creating_approval() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    _seed_assets(session_factory)
    planner = RecordingTaskPlanner(
        ExecutionTaskPlan(
            outcome="unsupported",
            asset_id="asset_caddy",
            objective="当前没有可执行的受控能力",
            details=["没有与该任务匹配的已注册 Playbook"],
            reason="当前能力目录不支持该任务",
        )
    )
    _configure_app(session_factory, planner)

    try:
        response = TestClient(app).post(
            "/api/execution-tasks",
            json={
                "idempotency_key": "ui-task-unsupported-001",
                "asset_ref": "asset_caddy",
                "description": "安装一个新的数据库服务",
            },
        )

        assert response.status_code == 201
        assert response.json()["status"] == "unsupported"
        assert response.json()["approval_request_id"] is None
        with session_factory() as session:
            assert session.scalar(select(ApprovalRequest)) is None
    finally:
        app.dependency_overrides.clear()


def test_ping_task_rejects_shell_suffix_without_truncating_target() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    _seed_assets(session_factory)
    planner = RecordingTaskPlanner(
        ExecutionTaskPlan(
            outcome="planned",
            asset_id="asset_caddy",
            objective="检测目标连通性",
            details=["执行受控 Ping 检测"],
            playbook_id="host_ping_check",
        )
    )
    _configure_app(session_factory, planner)

    try:
        response = TestClient(app).post(
            "/api/execution-tasks",
            json={
                "idempotency_key": "ui-task-ping-injection-001",
                "asset_ref": "asset_caddy",
                "description": "ping 8.8.8.8;id",
            },
        )

        assert response.status_code == 422
        assert response.json()["detail"] == "请在任务描述中填写要检测的 IP 地址或域名"
        with session_factory() as session:
            assert session.scalar(select(ApprovalRequest)) is None
    finally:
        app.dependency_overrides.clear()


def _configure_app(session_factory, planner: RecordingTaskPlanner, *, runtime_mode: str = "off") -> None:
    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[center_main.get_execution_task_planner] = lambda: planner
    app.dependency_overrides[center_main.get_agent_runtime_mode] = lambda: runtime_mode
    app.dependency_overrides[center_main.get_agent_task_enqueuer] = lambda: (lambda _task_id: None)
    state.license_claims = _active_claims()
    state.last_heartbeat_at = datetime.now(timezone.utc)


def _seed_assets(session_factory) -> None:
    with session_factory() as session:
        session.add_all(
            [
                Asset(asset_id="asset_nginx_1", hostname="web-nginx-01", ip="192.168.88.101", asset_type="nginx", os_type="linux", tags=["生产区", "主站"]),
                Asset(asset_id="asset_nginx_2", hostname="web-nginx-02", ip="192.168.88.102", asset_type="nginx", os_type="linux", tags=["生产区", "备用"]),
                Asset(asset_id="asset_caddy", hostname="edge-caddy-03", ip="192.168.88.103", asset_type="caddy", os_type="linux", tags=["边缘区"]),
            ]
        )
        session.commit()


def _active_claims() -> LicenseClaims:
    now = datetime.now(timezone.utc)
    return LicenseClaims(
        license_id="lic_execution_task",
        customer_id="cust_execution_task",
        partner_id="partner_execution_task",
        installation_id="inst_execution_task",
        max_assets=100,
        enabled_features=["ai_analysis", "playbook_execution"],
        allowed_modes=["playbook"],
        issued_at=now - timedelta(minutes=1),
        expires_at=now + timedelta(days=30),
        grace_period_days=7,
    )
