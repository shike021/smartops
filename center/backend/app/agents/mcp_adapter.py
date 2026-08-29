"""SmartOps MCP adapter exposing only the tools authorized by one ExecutionGrant.

The adapter is intentionally context-bound: IDs come from the Center Worker
environment, never from model arguments. Asset credentials remain inside the
Center executors and are not returned through MCP.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, TextIO

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from aiops_common.safe_text import assert_no_secret_material
from center.backend.app.action.execution_capabilities import (
    get_execution_capability,
    list_execution_capability_metadata,
)
from center.backend.app.agents.execution import ExecutionAgent
from center.backend.app.agents.repository import AgentRuntimeRepository, ClaimedAgentTask
from center.backend.app.db.session import SessionLocal
from center.backend.app.models import (
    ActionRun,
    AgentStep,
    AgentTask,
    ExecutionGrant,
    ExecutionTask,
)
from center.backend.app.services.execution_workflow import ExecutionWorkflowRepository


MCP_TO_QUALIFIED_TOOL = {
    "execution_observe_v1": "execution.observe.v1",
    "execution_execute_v1": "execution.execute.v1",
    "execution_verify_v1": "execution.verify.v1",
}
MCP_TO_QUALIFIED_TOOL.update(
    {
        str(item["tool_name"]).replace(".", "_"): str(item["tool_name"])
        for item in list_execution_capability_metadata()
    }
)
QUALIFIED_TO_MCP_TOOL = {value: key for key, value in MCP_TO_QUALIFIED_TOOL.items()}


@dataclass(frozen=True)
class MCPBoundContext:
    session_id: str
    task_id: str
    execution_task_id: str
    plan_id: str
    grant_id: str

    @classmethod
    def from_environment(cls) -> "MCPBoundContext":
        values = {
            "session_id": os.getenv("SMARTOPS_MCP_SESSION_ID", ""),
            "task_id": os.getenv("SMARTOPS_MCP_TASK_ID", ""),
            "execution_task_id": os.getenv("SMARTOPS_MCP_EXECUTION_TASK_ID", ""),
            "plan_id": os.getenv("SMARTOPS_MCP_PLAN_ID", ""),
            "grant_id": os.getenv("SMARTOPS_MCP_GRANT_ID", ""),
        }
        if not all(values.values()):
            raise RuntimeError("SmartOps MCP execution context is incomplete")
        return cls(**values)


class SmartOpsMCPGateway:
    def __init__(
        self,
        session: Session,
        context: MCPBoundContext,
        *,
        execution_agent: ExecutionAgent | None = None,
    ) -> None:
        self.session = session
        self.context = context
        self.execution_agent = execution_agent or ExecutionAgent(session)

    def list_tools(self) -> list[dict[str, Any]]:
        grant = self._active_grant(allow_consumed=True)
        tools: list[dict[str, Any]] = []
        for qualified_name in list(grant.allowed_tools or []):
            mcp_name = QUALIFIED_TO_MCP_TOOL.get(str(qualified_name))
            if mcp_name is None:
                continue
            if qualified_name in {"execution.observe.v1", "execution.verify.v1"}:
                read_only = True
                description = (
                    "读取当前授权任务的安全验证结果"
                    if qualified_name == "execution.verify.v1"
                    else "按当前不可变计划执行已授权的 SmartOps 只读工具"
                )
            elif qualified_name == "execution.execute.v1":
                read_only = False
                description = "按当前不可变计划执行已授权的旧版兼容工具"
            else:
                capability = get_execution_capability(str(qualified_name))
                read_only = capability.is_read_only
                description = capability.description
            tools.append(
                {
                    "name": mcp_name,
                    "description": description,
                    "inputSchema": {
                        "type": "object",
                        "properties": {},
                        "additionalProperties": False,
                    },
                    "annotations": {
                        "readOnlyHint": read_only,
                        "destructiveHint": not read_only,
                        "idempotentHint": True,
                    },
                }
            )
        return tools

    def call_tool(self, mcp_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        grant = self._active_grant(allow_consumed=True)
        if arguments:
            self._queue_scope_replan(grant, reason="model_defined_arguments")
            raise ValueError("SmartOps MCP tools do not accept model-defined execution parameters")
        qualified_name = MCP_TO_QUALIFIED_TOOL.get(mcp_name)
        if qualified_name is None:
            self._queue_scope_replan(grant, reason="tool_not_registered")
            raise ValueError("MCP tool is not registered")
        if qualified_name not in set(grant.allowed_tools or []):
            self._queue_scope_replan(grant, reason="tool_outside_grant")
            raise ValueError("MCP tool is outside the ExecutionGrant scope")
        self._reserve_tool_call(grant)
        self._append_tool_event("tool.started", grant, qualified_name)
        try:
            if qualified_name == "execution.verify.v1":
                result = self._verification_result(grant)
            else:
                task = self._claimed_task()
                dispatch = self.execution_agent.run(task)
                if dispatch.after_state_commit is not None:
                    dispatch.after_state_commit()
                result = dispatch.output_summary
        except Exception as exc:
            self._append_tool_event(
                "tool.failed",
                grant,
                qualified_name,
                error_category=type(exc).__name__[:64],
            )
            raise
        assert_no_secret_material(result, path="mcp_tool_result")
        self._append_tool_event(
            "tool.completed",
            grant,
            qualified_name,
            result=result,
        )
        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(result, ensure_ascii=False, sort_keys=True),
                }
            ],
            "structuredContent": result,
            "isError": False,
        }

    def _append_tool_event(
        self,
        event_type: str,
        grant: ExecutionGrant,
        tool_name: str,
        *,
        result: dict[str, Any] | None = None,
        error_category: str | None = None,
    ) -> None:
        payload: dict[str, Any] = {
            "grant_id": grant.grant_id,
            "plan_id": self.context.plan_id,
            "tool_name": tool_name,
        }
        if result is not None:
            payload["status"] = str(result.get("status") or "completed")[:32]
            action_run_id = str(result.get("action_run_id") or "")[:64]
            if action_run_id:
                payload["action_run_id"] = action_run_id
        if error_category:
            payload["error_category"] = error_category
        ExecutionWorkflowRepository(self.session).append_event(
            self.context.execution_task_id,
            producer="execution_verification",
            event_type=event_type,
            payload=payload,
            correlation_id=self.context.execution_task_id,
            causation_id=self.context.task_id,
        )

    def _queue_scope_replan(self, grant: ExecutionGrant, *, reason: str) -> None:
        grant_query = select(ExecutionGrant).where(ExecutionGrant.grant_id == grant.grant_id)
        task_query = select(ExecutionTask).where(
            ExecutionTask.execution_task_id == self.context.execution_task_id
        )
        if self.session.get_bind().dialect.name == "postgresql":
            grant_query = grant_query.with_for_update()
            task_query = task_query.with_for_update()
        locked_grant = self.session.scalar(grant_query)
        task = self.session.scalar(task_query)
        if locked_grant is None or task is None:
            return
        action = self.session.scalar(
            select(ActionRun)
            .where(ActionRun.grant_id == locked_grant.grant_id)
            .order_by(ActionRun.created_at.desc())
            .limit(1)
        )
        if action is not None:
            # An external effect may already have started. The caller must retain
            # the normal uncertain-result path instead of planning a replacement.
            return
        already_queued = (
            task.status == "planning_queued"
            and task.failure_category == "approval_scope_exceeded"
        )
        if not already_queued:
            locked_grant.status = "revoked"
            task.status = "planning_queued"
            task.current_phase = "planning"
            task.failure_category = "approval_scope_exceeded"
            task.version += 1
            self.session.commit()
            ExecutionWorkflowRepository(self.session).append_event(
                task.execution_task_id,
                producer="execution_verification",
                event_type="approval.scope_exceeded",
                payload={
                    "grant_id": locked_grant.grant_id,
                    "plan_id": self.context.plan_id,
                    "reason": reason,
                },
                correlation_id=task.execution_task_id,
                causation_id=self.context.task_id,
            )
        AgentRuntimeRepository(self.session).enqueue_task(
            task.agent_session_id or self.context.session_id,
            "supervisor",
            "执行请求超出原授权范围，重新生成执行计划",
            {
                "workflow_kind": "operator_execution",
                "execution_task_id": task.execution_task_id,
            },
            f"execution-scope-replan:{task.execution_task_id}:v{task.version}",
            max_attempts=3,
        )

    def _active_grant(self, *, allow_consumed: bool) -> ExecutionGrant:
        grant = self.session.get(ExecutionGrant, self.context.grant_id)
        if grant is None:
            raise ValueError("ExecutionGrant does not exist")
        expires_at = grant.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at <= datetime.now(timezone.utc):
            raise ValueError("ExecutionGrant expired")
        allowed_statuses = {"active", "consumed"} if allow_consumed else {"active"}
        if grant.status not in allowed_statuses:
            raise ValueError("ExecutionGrant is not usable")
        if (
            grant.execution_task_id != self.context.execution_task_id
            or grant.plan_id != self.context.plan_id
        ):
            raise ValueError("ExecutionGrant does not match the bound MCP context")
        return grant

    def _reserve_tool_call(self, grant: ExecutionGrant) -> None:
        reserved = self.session.execute(
            update(ExecutionGrant)
            .where(
                ExecutionGrant.grant_id == grant.grant_id,
                ExecutionGrant.status.in_(("active", "consumed")),
                ExecutionGrant.tool_call_count < ExecutionGrant.max_tool_calls,
            )
            .values(tool_call_count=ExecutionGrant.tool_call_count + 1)
            .execution_options(synchronize_session=False)
            .returning(ExecutionGrant.grant_id)
        ).scalar_one_or_none()
        if reserved is None:
            self.session.rollback()
            raise ValueError("ExecutionGrant tool call limit exceeded")
        self.session.commit()
        self.session.refresh(grant)

    def _claimed_task(self) -> ClaimedAgentTask:
        task = self.session.get(AgentTask, self.context.task_id)
        step = self.session.scalar(
            select(AgentStep)
            .where(
                AgentStep.task_id == self.context.task_id,
                AgentStep.status == "running",
            )
            .order_by(AgentStep.created_at.desc())
            .limit(1)
        )
        if (
            task is None
            or step is None
            or task.status != "running"
            or task.session_id != self.context.session_id
            or not task.lease_token
            or task.lease_expires_at is None
        ):
            raise ValueError("bound Agent execution step is not running")
        return ClaimedAgentTask(
            task_id=task.task_id,
            session_id=task.session_id,
            agent_type=task.agent_type,
            objective=task.objective,
            input_refs=dict(task.input_refs or {}),
            priority=task.priority,
            attempts=task.attempts,
            step_id=step.step_id,
            lease_token=task.lease_token,
            lease_expires_at=task.lease_expires_at,
        )

    def _verification_result(self, grant: ExecutionGrant) -> dict[str, Any]:
        action = self.session.scalar(
            select(ActionRun)
            .where(ActionRun.grant_id == grant.grant_id)
            .order_by(ActionRun.created_at.desc())
            .limit(1)
        )
        if action is None:
            return {"status": "not_started", "action_run_id": None, "result_summary": {}}
        return {
            "status": action.status,
            "action_run_id": action.action_run_id,
            "result_summary": dict(action.result_summary or {}),
            "verification": {
                "status": str((action.verification_result or {}).get("status") or "pending"),
                "checks": [
                    {
                        "name": str(item.get("name") or "验证"),
                        "status": str(item.get("status") or "unknown"),
                    }
                    for item in list((action.verification_result or {}).get("checks") or [])[:20]
                    if isinstance(item, dict)
                ],
            },
        }


def serve_stdio(stdin: TextIO = sys.stdin, stdout: TextIO = sys.stdout) -> None:
    context = MCPBoundContext.from_environment()
    with SessionLocal() as session:
        gateway = SmartOpsMCPGateway(session, context)
        for line in stdin:
            request: Any = None
            try:
                request = json.loads(line)
                request_id = request.get("id")
                method = request.get("method")
                if method == "initialize":
                    result = {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "smartops-mcp", "version": "1.0.0"},
                    }
                elif method == "tools/list":
                    result = {"tools": gateway.list_tools()}
                elif method == "tools/call":
                    params = request.get("params") or {}
                    result = gateway.call_tool(
                        str(params.get("name") or ""),
                        dict(params.get("arguments") or {}),
                    )
                elif method == "notifications/initialized":
                    continue
                else:
                    raise ValueError("unsupported MCP method")
                response = {"jsonrpc": "2.0", "id": request_id, "result": result}
            except Exception as exc:
                response = {
                    "jsonrpc": "2.0",
                    "id": request.get("id") if isinstance(request, dict) else None,
                    "error": {"code": -32000, "message": str(exc)[:500]},
                }
            stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            stdout.flush()


if __name__ == "__main__":
    serve_stdio()


__all__ = ["MCPBoundContext", "SmartOpsMCPGateway", "serve_stdio"]
