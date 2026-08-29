from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any, Protocol
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from aiops_common.agent_contracts import AgentModelResponse, ExecutionTaskPlan
from aiops_common.playbooks import PlaybookError, validate_network_target
from aiops_common.safe_text import assert_no_secret_material
from center.backend.app.action.execution_capabilities import (
    CODEX_AGENT_TOOL_NAME,
    ExecutionCapabilityError,
    get_execution_capability,
    list_planning_capability_metadata,
)
from center.backend.app.action.playbook_executor import list_playbook_metadata, load_registered_playbook
from center.backend.app.agents.approval import (
    ApprovalAgent,
    ApprovalAgentRequest,
    build_approval_snapshot,
)
from center.backend.app.agents.modes import action_agents_take_over
from center.backend.app.agents.repository import AgentRuntimeRepository
from center.backend.app.analyzer.provider import AIProviderError, AITransport, default_ai_transport
from center.backend.app.models import Asset, ExecutionTask, User
from center.backend.app.schemas import ApprovalRequestCreate, ExecutionTaskCreate
from center.backend.app.services.audit import record_audit
from center.backend.app.services.incidents import ApprovalRepository


class ExecutionTaskError(RuntimeError):
    def __init__(self, detail: str, status_code: int = 422) -> None:
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code


class ExecutionTaskPlanner(Protocol):
    def plan(self, *, request_id: str, context: dict[str, Any]) -> ExecutionTaskPlan:
        ...


class ManagedExecutionTaskPlanner:
    def __init__(
        self,
        *,
        cloud_url: str,
        installation_token: str,
        transport: AITransport | None = None,
        timeout_seconds: int = 60,
    ) -> None:
        self.cloud_url = cloud_url.rstrip("/")
        self.installation_token = installation_token
        self.transport = transport or default_ai_transport
        self.timeout_seconds = timeout_seconds

    def plan(self, *, request_id: str, context: dict[str, Any]) -> ExecutionTaskPlan:
        try:
            response = self.transport(
                f"{self.cloud_url}/api/cloud/ai/analyze",
                {
                    "Authorization": f"Bearer {self.installation_token}",
                    "Content-Type": "application/json",
                },
                {
                    "workload": "execution_task_planning",
                    "request_id": request_id,
                    "schema_version": "v1",
                    "context": context,
                },
                self.timeout_seconds,
            )
            envelope = AgentModelResponse.model_validate(response)
            if envelope.workload != "execution_task_planning" or envelope.request_id != request_id:
                raise ExecutionTaskError("AI 任务规划响应标识不匹配", 502)
            return ExecutionTaskPlan.model_validate(envelope.decision.model_dump(mode="python"))
        except ExecutionTaskError:
            raise
        except AIProviderError as exc:
            detail = str(exc)
            if "HTTP 422" in detail:
                raise ExecutionTaskError(
                    "Cloud 托管 AI 任务规划接口版本不兼容，请升级云端授权中心后重试。",
                    503,
                ) from exc
            if "HTTP 401" in detail or "HTTP 403" in detail:
                raise ExecutionTaskError(
                    "Cloud 托管 AI 任务规划授权失败，请重新激活许可证后重试。",
                    503,
                ) from exc
            if "request failed" in detail:
                raise ExecutionTaskError(
                    "Cloud 托管 AI 任务规划服务当前无法连接，请检查本地中心到云端的网络。",
                    503,
                ) from exc
            raise ExecutionTaskError("Cloud 托管 AI 任务规划失败，请稍后重试。", 502) from exc
        except (ValidationError, KeyError, TypeError, ValueError) as exc:
            raise ExecutionTaskError(
                "Cloud 返回的 AI 任务规划结果不符合约定，请检查云端模型配置后重试。",
                502,
            ) from exc


class ExecutionTaskService:
    def __init__(
        self,
        session: Session,
        planner: ExecutionTaskPlanner,
        *,
        runtime_mode: str,
        requested_by_user_id: int | None = None,
        task_enqueuer: Callable[[str], None] | None = None,
    ) -> None:
        self.session = session
        self.planner = planner
        self.runtime_mode = runtime_mode
        self.requested_by_user_id = requested_by_user_id
        self.task_enqueuer = task_enqueuer

    def list(self) -> list[ExecutionTask]:
        return list(
            self.session.scalars(
                select(ExecutionTask).order_by(
                    ExecutionTask.created_at.desc(),
                    ExecutionTask.execution_task_id.desc(),
                )
            )
        )

    def create(self, payload: ExecutionTaskCreate) -> tuple[ExecutionTask, bool]:
        existing = self._get_by_idempotency_key(payload.idempotency_key)
        if existing is not None:
            return existing, False

        asset_ref = (payload.asset_ref or "").strip()
        try:
            assert_no_secret_material(
                {"description": payload.description, "asset_ref": asset_ref},
                path="execution_task_request",
            )
        except ValueError as exc:
            raise ExecutionTaskError(str(exc)) from exc

        if self.requested_by_user_id is not None:
            requester = self.session.get(User, self.requested_by_user_id)
            if requester is None or not requester.is_active:
                raise ExecutionTaskError("当前任务发起人不存在或已停用", 403)

        assets = list(self.session.scalars(select(Asset).order_by(Asset.asset_id)))
        if not assets:
            raise ExecutionTaskError("当前没有可用资产，请先录入资产")
        resolved_asset = self._match_asset(asset_ref, assets) if asset_ref else None
        asynchronous = self.runtime_mode in {"shadow", "diagnosis", "active"}
        all_playbooks = [
            item for item in list_playbook_metadata() if bool(item.get("requires_approval"))
        ]
        playbooks = _eligible_playbooks(payload.description, all_playbooks)
        capabilities = _eligible_capabilities(
            payload.description,
            list_planning_capability_metadata(),
        )
        if not asynchronous and not playbooks:
            raise ExecutionTaskError("当前没有与任务匹配的受控执行 Playbook", 409)

        record = ExecutionTask(
            execution_task_id=f"optask_{uuid4().hex}",
            idempotency_key=payload.idempotency_key,
            description=payload.description.strip(),
            asset_id=resolved_asset.asset_id if resolved_asset else None,
            asset_resolution="input_match" if resolved_asset else None,
            status="planning_queued" if asynchronous else "planning",
            current_phase="planning",
            requested_by_user_id=self.requested_by_user_id,
            version=1,
            last_event_sequence=0,
        )
        self.session.add(record)
        try:
            self.session.commit()
        except IntegrityError:
            self.session.rollback()
            replay = self._get_by_idempotency_key(payload.idempotency_key)
            if replay is not None:
                return replay, False
            raise
        self.session.refresh(record)

        if asynchronous:
            self._queue_async_planning(record)
            self.session.refresh(record)
            return record, True

        context = {
            "task_description": record.description,
            "resolved_asset_id": resolved_asset.asset_id if resolved_asset else None,
            "asset_catalog": [
                {
                    "asset_id": asset.asset_id,
                    "hostname": asset.hostname,
                    "ip": asset.ip,
                    "asset_type": asset.asset_type,
                    "tags": [str(tag) for tag in (asset.tags or [])],
                }
                for asset in assets
            ],
            "playbook_catalog": [
                {
                    "playbook_id": str(item["playbook_id"]),
                    "name": str(item["name"]),
                    "asset_types": [str(value) for value in (item.get("asset_types") or [])],
                    "risk_level": str(item["risk_level"]),
                    "is_read_only": bool(item.get("is_read_only")),
                }
                for item in playbooks
            ],
        }
        try:
            assert_no_secret_material(context, path="execution_task_context")
            plan = self.planner.plan(request_id=record.execution_task_id, context=context)
            assert_no_secret_material(plan, path="execution_task_plan")
            if plan.outcome == "unsupported":
                self._record_unsupported(record, plan, assets, resolved_asset)
                return record, True
            selected_asset = self._validate_plan(plan, assets, playbooks, resolved_asset)
            assert plan.playbook_id is not None
            selected_playbook = next(item for item in playbooks if item["playbook_id"] == plan.playbook_id)
            risk_level = str(selected_playbook["risk_level"])
            if risk_level not in {"R1", "R2"}:
                raise ExecutionTaskError("任务 Playbook 风险等级不支持自动发起审批", 409)

            record.asset_id = selected_asset.asset_id
            record.asset_resolution = "input_match" if resolved_asset else "ai_description"
            record.objective = plan.objective
            record.details = list(plan.details)
            record.playbook_id = plan.playbook_id
            record.risk_level = risk_level
            self.session.commit()

            params = _derive_playbook_params(record.description, record.playbook_id)
            try:
                load_registered_playbook(record.playbook_id).render_commands(params)
            except (PlaybookError, ValueError) as exc:
                raise ExecutionTaskError("任务参数未通过受控 Playbook 校验", 422) from exc
            approval_id, agent_session_id = self._create_pending_approval(record, params)
            record.approval_request_id = approval_id
            record.agent_session_id = agent_session_id
            record.status = "pending_approval"
            record_audit(
                self.session,
                "execution_task_created",
                {
                    "execution_task_id": record.execution_task_id,
                    "asset_id": record.asset_id,
                    "approval_request_id": approval_id,
                    "risk_level": record.risk_level,
                    "status": record.status,
                },
                source="console",
                object_type="execution_task",
                object_id=record.execution_task_id,
                result="success",
                risk_level=record.risk_level,
                summary="执行任务已生成并进入审批",
            )
            self.session.commit()
            self.session.refresh(record)
            return record, True
        except ExecutionTaskError:
            self._mark_failed(record)
            raise
        except Exception as exc:
            self._mark_failed(record)
            raise ExecutionTaskError("任务生成失败，请稍后重试", 502) from exc

    def _queue_async_planning(self, record: ExecutionTask) -> None:
        from center.backend.app.services.execution_workflow import ExecutionWorkflowRepository

        repository = AgentRuntimeRepository(self.session)
        runtime_session = repository.create_session(
            kind="operator_execution",
            goal="分析用户任务并生成受控执行计划",
            trigger_source="console",
            asset_ids=[record.asset_id] if record.asset_id else [],
            runtime_mode=self.runtime_mode,
            actor_user_id=self.requested_by_user_id,
        )
        persisted = self.session.get(ExecutionTask, record.execution_task_id)
        assert persisted is not None
        persisted.agent_session_id = runtime_session.session_id
        self.session.commit()
        ExecutionWorkflowRepository(self.session).append_event(
            persisted.execution_task_id,
            producer="supervisor",
            event_type="execution.task.created",
            payload={
                "execution_task_id": persisted.execution_task_id,
                "status": "planning_queued",
            },
            correlation_id=persisted.execution_task_id,
        )
        agent_task = repository.enqueue_task(
            runtime_session.session_id,
            "supervisor",
            "分析用户任务并生成受控执行计划",
            {
                "workflow_kind": "operator_execution",
                "execution_task_id": persisted.execution_task_id,
            },
            f"execution-planning:{persisted.execution_task_id}:v1",
            max_attempts=3,
        )
        record_audit(
            self.session,
            "execution_task_queued",
            {
                "execution_task_id": persisted.execution_task_id,
                "agent_session_id": runtime_session.session_id,
                "agent_task_id": agent_task.task_id,
                "status": persisted.status,
            },
            source="console",
            object_type="execution_task",
            object_id=persisted.execution_task_id,
            result="success",
            summary="执行任务已受理并进入异步规划",
        )
        self.session.commit()
        if self.task_enqueuer is not None:
            self.task_enqueuer(agent_task.task_id)

    def _match_asset(self, asset_ref: str, assets: list[Asset]) -> Asset:
        query = _normalize(asset_ref)
        exact = [
            asset
            for asset in assets
            if query in {_normalize(asset.asset_id), _normalize(asset.hostname), _normalize(asset.ip)}
        ]
        if len(exact) == 1:
            return exact[0]
        partial = [
            asset
            for asset in assets
            if any(
                query in _normalize(value)
                for value in [asset.asset_id, asset.hostname, asset.ip, *(asset.tags or [])]
            )
        ]
        if len(partial) > 1:
            raise ExecutionTaskError("输入内容匹配到多个资产，请输入更完整的资产名称或 IP")
        if not partial:
            raise ExecutionTaskError("输入内容未匹配到资产，请检查后重试")
        return partial[0]

    def _validate_plan(
        self,
        plan: ExecutionTaskPlan,
        assets: list[Asset],
        playbooks: list[dict[str, object]],
        resolved_asset: Asset | None,
    ) -> Asset:
        if plan.outcome != "planned" or not plan.asset_id or not plan.playbook_id:
            raise ExecutionTaskError("AI 返回的任务规划状态无效", 502)
        selected_asset = next((asset for asset in assets if asset.asset_id == plan.asset_id), None)
        if selected_asset is None:
            raise ExecutionTaskError("AI 返回了资产目录之外的资产", 502)
        if resolved_asset is not None and selected_asset.asset_id != resolved_asset.asset_id:
            raise ExecutionTaskError("AI 返回的资产与输入匹配结果不一致", 502)
        selected_playbook = next((item for item in playbooks if item["playbook_id"] == plan.playbook_id), None)
        if selected_playbook is None:
            raise ExecutionTaskError("AI 返回了未注册的 Playbook", 502)
        supported_types = {str(value) for value in (selected_playbook.get("asset_types") or [])}
        if selected_asset.asset_type not in supported_types:
            raise ExecutionTaskError("AI 返回的 Playbook 与目标资产类型不兼容", 502)
        return selected_asset

    def _record_unsupported(
        self,
        record: ExecutionTask,
        plan: ExecutionTaskPlan,
        assets: list[Asset],
        resolved_asset: Asset | None,
    ) -> None:
        selected_asset = resolved_asset
        if plan.asset_id:
            selected_asset = next((asset for asset in assets if asset.asset_id == plan.asset_id), None)
            if selected_asset is None:
                raise ExecutionTaskError("AI 返回了资产目录之外的资产", 502)
            if resolved_asset is not None and selected_asset.asset_id != resolved_asset.asset_id:
                raise ExecutionTaskError("AI 返回的资产与输入匹配结果不一致", 502)
        record.asset_id = selected_asset.asset_id if selected_asset else None
        record.asset_resolution = (
            "input_match" if resolved_asset else "ai_description" if selected_asset else None
        )
        record.objective = plan.objective
        record.details = list(plan.details)
        record.playbook_id = None
        record.risk_level = None
        record.status = "unsupported"
        record_audit(
            self.session,
            "execution_task_unsupported",
            {
                "execution_task_id": record.execution_task_id,
                "asset_id": record.asset_id,
                "status": record.status,
            },
            source="console",
            object_type="execution_task",
            object_id=record.execution_task_id,
            result="success",
            summary="任务已识别，但当前没有匹配的受控执行能力",
        )
        self.session.commit()
        self.session.refresh(record)

    def _create_pending_approval(
        self,
        record: ExecutionTask,
        playbook_params: dict[str, str],
    ) -> tuple[str, str | None]:
        assert record.asset_id and record.playbook_id and record.risk_level
        request = ApprovalAgentRequest(
            incident_id=record.execution_task_id,
            playbook_id=record.playbook_id,
            risk_level=record.risk_level,
            params={"asset_id": record.asset_id, **playbook_params},
            channel_id="console",
            approval_group="运维审批组",
            evidence_revision=1,
        )
        if action_agents_take_over(self.runtime_mode):
            repository = AgentRuntimeRepository(self.session)
            runtime_session = repository.create_session(
                kind="operator_execution_task",
                goal="为用户创建的受控任务发起审批",
                trigger_source="console",
                asset_ids=[record.asset_id],
                runtime_mode="active",
            )
            task = repository.enqueue_task(
                runtime_session.session_id,
                "approval",
                "为用户创建的受控任务发起审批",
                request.model_dump(mode="json"),
                f"execution-task-approval:{record.execution_task_id}",
                max_attempts=1,
            )
            claimed = repository.claim_task(task.task_id)
            if claimed is None:
                raise ExecutionTaskError("审批任务创建失败", 502)
            result = ApprovalAgent(self.session).run(claimed)
            approval_id = result.output_summary.get("approval_request_id")
            if result.state != "waiting_external" or not approval_id:
                raise ExecutionTaskError("审批任务未进入等待状态", 502)
            if not repository.defer_task(claimed.task_id, claimed.lease_token, result.output_summary):
                raise ExecutionTaskError("审批任务状态保存失败", 502)
            return str(approval_id), runtime_session.session_id

        snapshot = build_approval_snapshot(request)
        approval_repository = ApprovalRepository(self.session)
        approval = approval_repository.create(
            approval_repository.next_approval_id(),
            record.execution_task_id,
            ApprovalRequestCreate(
                playbook_id=record.playbook_id,
                risk_level=record.risk_level,
                channel_id=request.channel_id,
                approval_group=request.approval_group,
                params=request.params,
                action_snapshot=snapshot.model_dump(mode="json"),
            ),
        )
        return approval.approval_request_id, None

    def _get_by_idempotency_key(self, idempotency_key: str) -> ExecutionTask | None:
        return self.session.scalar(
            select(ExecutionTask).where(ExecutionTask.idempotency_key == idempotency_key)
        )

    def _mark_failed(self, record: ExecutionTask) -> None:
        self.session.rollback()
        persisted = self.session.get(ExecutionTask, record.execution_task_id)
        if persisted is None:
            return
        persisted.status = "planning_failed"
        record_audit(
            self.session,
            "execution_task_planning_failed",
            {"execution_task_id": persisted.execution_task_id, "status": persisted.status},
            source="console",
            object_type="execution_task",
            object_id=persisted.execution_task_id,
            result="failed",
            summary="执行任务生成失败",
        )
        self.session.commit()


def execution_task_to_dict(record: ExecutionTask) -> dict[str, Any]:
    return {
        "execution_task_id": record.execution_task_id,
        "description": record.description,
        "asset_id": record.asset_id,
        "asset_resolution": record.asset_resolution,
        "objective": record.objective,
        "details": list(record.details or []),
        "playbook_id": record.playbook_id,
        "capability_id": record.capability_id,
        "risk_level": record.risk_level,
        "status": record.status,
        "approval_request_id": record.approval_request_id,
        "agent_session_id": record.agent_session_id,
        "requested_by_user_id": record.requested_by_user_id,
        "current_phase": record.current_phase,
        "active_plan_id": record.active_plan_id,
        "version": record.version,
        "last_event_sequence": record.last_event_sequence,
        "failure_category": record.failure_category,
        "created_at": record.created_at.isoformat() if record.created_at else None,
        "updated_at": record.updated_at.isoformat() if record.updated_at else None,
    }


def list_execution_tasks(session: Session) -> list[ExecutionTask]:
    return list(
        session.scalars(
            select(ExecutionTask).order_by(
                ExecutionTask.created_at.desc(),
                ExecutionTask.execution_task_id.desc(),
            )
        )
    )


def _normalize(value: object) -> str:
    return " ".join(str(value).strip().casefold().split())


def _eligible_playbooks(
    description: str,
    playbooks: list[dict[str, object]],
) -> list[dict[str, object]]:
    normalized = _normalize(description)
    if any(token in normalized for token in ("硬盘", "磁盘", "filesystem", "disk usage", "df -h")):
        return [item for item in playbooks if item.get("playbook_id") == "host_disk_usage"]
    if _is_ping_intent(normalized):
        return [item for item in playbooks if item.get("playbook_id") == "host_ping_check"]
    for service in ("nginx", "caddy"):
        if service not in normalized:
            continue
        suffix = "reload" if any(token in normalized for token in ("reload", "重载", "重新加载")) else "config_test"
        expected = f"{service}_{suffix}"
        return [item for item in playbooks if item.get("playbook_id") == expected]
    return playbooks


def _is_ping_intent(description: str) -> bool:
    return "ping" in description or any(
        token in description for token in ("网络延时", "网络时延", "丢包率", "连通性")
    )


def _derive_playbook_params(description: str, playbook_id: str) -> dict[str, str]:
    if playbook_id != "host_ping_check":
        return {}
    if not _is_ping_intent(_normalize(description)):
        raise ExecutionTaskError("任务描述与 Ping Playbook 不匹配", 422)
    explicit_target = re.search(r"(?i)ping\s+([!-~]+)", description)
    candidates = [explicit_target.group(1)] if explicit_target else re.findall(r"[!-~]+", description)
    for candidate in candidates:
        if candidate.casefold() == "ping":
            continue
        try:
            return {"target": validate_network_target(candidate)}
        except PlaybookError:
            continue
    raise ExecutionTaskError("请在任务描述中填写要检测的 IP 地址或域名", 422)


def _eligible_capabilities(
    description: str,
    capabilities: list[dict[str, object]],
) -> list[dict[str, object]]:
    normalized = _normalize(description)
    expected: str | None = None
    if any(token in normalized for token in ("硬盘", "磁盘", "filesystem usage", "disk usage", "df -h")):
        expected = "host.disk_usage.v1"
    elif any(token in normalized for token in ("目录", "列出文件", "有哪些文件", "list directory")):
        expected = "host.filesystem_list.v1"
    elif _is_ping_intent(normalized):
        expected = "host.network_latency.v1"
    else:
        for service in ("nginx", "caddy"):
            if service not in normalized:
                continue
            action = "reload" if any(token in normalized for token in ("reload", "重载", "重新加载")) else "config_test"
            expected = f"{service}.{action}.v1"
            break
    generic = [item for item in capabilities if item.get("tool_name") == CODEX_AGENT_TOOL_NAME]
    # The three-phase workflow always hands new tasks to the general Codex Agent.
    # Specialized capabilities remain registered for historical approvals only.
    if generic:
        return generic
    if expected is None:
        return capabilities
    specialized = [item for item in capabilities if item.get("tool_name") == expected]
    return specialized


def _derive_capability_params(description: str, tool_name: str) -> dict[str, str]:
    if tool_name == "host.network_latency.v1":
        legacy = _derive_playbook_params(description, "host_ping_check")
        return get_execution_capability(tool_name).validate_params(legacy)
    if tool_name == "host.filesystem_list.v1":
        candidates = re.findall(r"(?<![A-Za-z0-9._-])(/[A-Za-z0-9._/-]*)", description)
        if not candidates:
            raise ExecutionTaskError("请在任务描述中填写要查看的绝对目录路径", 422)
        try:
            return get_execution_capability(tool_name).validate_params({"path": candidates[0]})
        except ExecutionCapabilityError as exc:
            raise ExecutionTaskError("任务描述中的目录路径不符合安全规则", 422) from exc
    try:
        return get_execution_capability(tool_name).validate_params({})
    except ExecutionCapabilityError as exc:
        raise ExecutionTaskError("任务参数未通过已注册执行工具校验", 422) from exc
