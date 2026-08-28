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
from center.backend.app.agents.execution import ExecutionAgent
from center.backend.app.agents.repository import ClaimedAgentTask
from center.backend.app.db.session import SessionLocal
from center.backend.app.models import ActionRun, AgentStep, AgentTask, ExecutionGrant


MCP_TO_QUALIFIED_TOOL = {
    "execution_observe_v1": "execution.observe.v1",
    "execution_execute_v1": "execution.execute.v1",
    "execution_verify_v1": "execution.verify.v1",
}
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
            read_only = qualified_name in {"execution.observe.v1", "execution.verify.v1"}
            tools.append(
                {
                    "name": mcp_name,
                    "description": (
                        "读取当前授权任务的安全验证结果"
                        if qualified_name == "execution.verify.v1"
                        else "按当前不可变计划执行已授权的 SmartOps 工具"
                    ),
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
        if arguments:
            raise ValueError("SmartOps MCP tools do not accept model-defined execution parameters")
        qualified_name = MCP_TO_QUALIFIED_TOOL.get(mcp_name)
        if qualified_name is None:
            raise ValueError("MCP tool is not registered")
        grant = self._active_grant(allow_consumed=True)
        if qualified_name not in set(grant.allowed_tools or []):
            raise ValueError("MCP tool is outside the ExecutionGrant scope")
        self._reserve_tool_call(grant)
        if qualified_name == "execution.verify.v1":
            result = self._verification_result(grant)
        else:
            task = self._claimed_task()
            dispatch = self.execution_agent.run(task)
            if dispatch.after_state_commit is not None:
                dispatch.after_state_commit()
            result = dispatch.output_summary
        assert_no_secret_material(result, path="mcp_tool_result")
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
