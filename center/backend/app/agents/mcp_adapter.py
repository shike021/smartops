"""SmartOps MCP adapter exposing only the tools authorized by one ExecutionGrant.

The adapter is intentionally context-bound: IDs come from the Center Worker
environment, never from model arguments. Asset credentials remain inside the
Center executors and are not returned through MCP.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, TextIO

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from aiops_common.crypto import sha256_hex
from aiops_common.safe_text import assert_no_secret_material, redact_secret_material
from center.backend.app.action.execution_capabilities import (
    CODEX_SHELL_TOOL_NAME,
    get_execution_capability,
    list_execution_capability_metadata,
)
from center.backend.app.agents.execution import ExecutionAgent
from center.backend.app.agents.repository import AgentRuntimeRepository, ClaimedAgentTask
from center.backend.app.db.session import SessionLocal
from center.backend.app.models import (
    ApprovalRequest,
    ActionRun,
    AgentStep,
    AgentTask,
    Asset,
    ExecutionGrant,
    ExecutionTask,
)
from center.backend.app.ssh.executor import AsyncSSHRemoteRunner, DatabaseSSHCommandExecutor
from center.backend.app.services.execution_workflow import ExecutionWorkflowRepository


MCP_TO_QUALIFIED_TOOL = {
    "host_shell_v1": CODEX_SHELL_TOOL_NAME,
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
        ssh_runner: Any | None = None,
        shell_executor: Any | None = None,
    ) -> None:
        self.session = session
        self.context = context
        self.execution_agent = execution_agent or ExecutionAgent(session)
        self.ssh_runner = ssh_runner or AsyncSSHRemoteRunner()
        self.shell_executor = shell_executor

    def list_tools(self) -> list[dict[str, Any]]:
        grant = self._active_grant(allow_consumed=True)
        target_asset = (
            self.session.get(Asset, str(grant.asset_ids[0]))
            if len(grant.asset_ids or []) == 1
            else None
        )
        tools: list[dict[str, Any]] = []
        for qualified_name in list(grant.allowed_tools or []):
            mcp_name = QUALIFIED_TO_MCP_TOOL.get(str(qualified_name))
            if mcp_name is None:
                continue
            if qualified_name == CODEX_SHELL_TOOL_NAME:
                read_only = grant.max_privilege == "read"
                if read_only and target_asset is not None and _is_routeros_target(
                    asset_platform_id=target_asset.platform_id,
                    asset_os_type=target_asset.os_type,
                ):
                    description = (
                        "在当前一次性授权的 RouterOS 资产上执行一个只读查询；"
                        "容器状态使用 /container print detail，日志使用 /log print where ...，"
                        "时间和系统信息使用 /system clock print 或 /system resource print；"
                        "每次只提交一个命令，禁止 start、stop、set、add、remove、文件输出和脚本表达式"
                    )
                else:
                    description = (
                        "在当前风险评估、资产和一次性授权范围内执行远程 Shell 命令；"
                        "R0 每次只允许一个只读命令，禁止 &&、分号、重定向和子 Shell；"
                        "磁盘容量与使用率使用 df -h 或 lsblk 查询，多个命令必须分次调用；"
                        "R1/R2 需已完成相应审批"
                    )
            elif qualified_name in {"execution.observe.v1", "execution.verify.v1"}:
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
                    "inputSchema": (
                        {
                            "type": "object",
                            "properties": {
                                "command": {"type": "string", "minLength": 1, "maxLength": 4000},
                                "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 300},
                            },
                            "required": ["command"],
                            "additionalProperties": False,
                        }
                        if qualified_name == CODEX_SHELL_TOOL_NAME
                        else {
                            "type": "object",
                            "properties": {},
                            "additionalProperties": False,
                        }
                    ),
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
        if arguments and mcp_name != "host_shell_v1":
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
            if qualified_name == CODEX_SHELL_TOOL_NAME:
                result = self._run_codex_shell(grant, arguments)
            elif qualified_name == "execution.verify.v1":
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

    def _run_codex_shell(
        self,
        grant: ExecutionGrant,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        self._claimed_task()
        if set(arguments) - {"command", "timeout_seconds"}:
            raise ValueError("Codex Shell 参数包含未授权字段")
        if len(grant.asset_ids or []) != 1:
            raise ValueError("Codex Shell 当前必须绑定一个目标资产")
        asset = self.session.get(Asset, str(grant.asset_ids[0]))
        if asset is None:
            raise ValueError("Codex Shell 目标资产不存在")
        command = validate_codex_shell_command(
            str(arguments.get("command") or ""),
            max_privilege=grant.max_privilege,
            asset_platform_id=asset.platform_id,
            asset_os_type=asset.os_type,
        )
        if not self.execution_agent.guard_client.check_feature("active", "playbook_execution"):
            raise ValueError("license does not permit controlled agent execution")
        approval = self.session.get(ApprovalRequest, grant.approval_request_id)
        if approval is None or approval.status != "approved":
            raise ValueError("Codex Shell 执行授权无效")
        timeout = int(arguments.get("timeout_seconds") or 60)
        timeout = max(1, min(timeout, grant.timeout_seconds, 300))
        action_run_id = f"act_{grant.grant_id.removeprefix('grant_')[:48]}"
        action = self.session.get(ActionRun, action_run_id)
        if action is None:
            action = ActionRun(
                action_run_id=action_run_id,
                approval_request_id=approval.approval_request_id,
                session_id=self.context.session_id,
                plan_id=self.context.plan_id,
                grant_id=grant.grant_id,
                agent_task_id=self.context.task_id,
                status="running",
                output_redacted=True,
                started_at=datetime.now(timezone.utc),
            )
            self.session.add(action)
            self.session.commit()
        elif action.status not in {"running", "success", "failed"}:
            raise ValueError("Codex Shell 执行记录当前不可继续")

        from center.backend.app.worker.actions import _acquire_asset_leases, _release_leases

        acquired = _acquire_asset_leases(
            self.session,
            action.action_run_id,
            [str(grant.asset_ids[0])],
            ttl_seconds=min(grant.timeout_seconds, 300),
        )
        try:
            if self.shell_executor is not None:
                output = self.shell_executor(str(grant.asset_ids[0]), command, timeout)
            else:
                output = DatabaseSSHCommandExecutor(self.session, self.ssh_runner)(
                    str(grant.asset_ids[0]),
                    command,
                    timeout,
                )
        finally:
            _release_leases(self.session, acquired.leases, acquired.lease_token)

        stdout = _safe_codex_output(output.stdout)
        stderr = _safe_codex_output(output.stderr)
        result_status = "success" if output.exit_code == 0 else "failed"
        existing_results = list((action.result_summary or {}).get("command_results") or [])
        existing_results.append(
            {
                "command_hash": sha256_hex(command),
                "stdout": stdout,
                "stderr": stderr,
                "exit_code": output.exit_code,
            }
        )
        existing_results = existing_results[-20:]
        aggregate_status = (
            "success"
            if all(int(item.get("exit_code") or 0) == 0 for item in existing_results)
            else "failed"
        )
        action.status = "running"
        action.stdout = None
        action.stderr = None
        action.exit_code = output.exit_code
        action.output_redacted = True
        action.result_summary = {
            "status": aggregate_status,
            "command_count": len(existing_results),
            "command_results": existing_results,
        }
        action.verification_result = {
            "status": aggregate_status,
            "summary": "命令执行成功" if aggregate_status == "success" else "命令执行失败",
            "checks": [
                {
                    "name": "Codex Shell",
                    "status": result_status,
                    "message": f"退出码 {output.exit_code}",
                }
            ],
        }
        self.session.commit()
        return {
            "status": result_status,
            "action_run_id": action.action_run_id,
            "stdout": stdout,
            "stderr": stderr,
            "exit_code": output.exit_code,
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


_R0_ALLOWED_COMMANDS = {
    "cat", "command", "date", "df", "du", "find", "free", "getent", "grep",
    "head", "hostname", "ip", "journalctl", "ls", "lsblk", "netstat", "pgrep", "ping",
    "ps", "pwd", "readlink", "rg", "ss", "stat", "systemctl", "tail", "test",
    "top", "uname", "uptime", "wc", "which",
}
_R0_FORBIDDEN_SHELL_SYNTAX = re.compile(r"(?:;|&&|\|\||>|<|`|\$\(|\n|\r)")
_ROUTEROS_R0_FORBIDDEN_SYNTAX = re.compile(r"(?:;|&&|\|\||\||>|<|`|\$|\[|\]|\{|\}|\\|\n|\r)")
_ROUTEROS_R0_PRINT_PATHS = {
    "/container",
    "/log",
    "/system/clock",
    "/system/resource",
}
_ROUTEROS_R0_FORBIDDEN_PRINT_TOKENS = {
    "add",
    "append",
    "disable",
    "edit",
    "enable",
    "export",
    "follow",
    "follow-only",
    "import",
    "remove",
    "reset",
    "run",
    "set",
    "show-sensitive",
    "start",
    "stop",
}


def validate_codex_shell_command(
    command: str,
    *,
    max_privilege: str,
    asset_platform_id: str | None = None,
    asset_os_type: str | None = None,
) -> str:
    command = command.strip()
    if not command or len(command) > 4000 or "\x00" in command:
        raise ValueError("Codex Shell 命令为空或超过限制")
    assert_no_secret_material(command, path="codex_shell.command")
    if max_privilege not in {"read", "controlled_write", "privileged"}:
        raise ValueError("Codex Shell 权限范围无效")
    if max_privilege != "read":
        return command
    if _is_routeros_target(
        asset_platform_id=asset_platform_id,
        asset_os_type=asset_os_type,
    ):
        return _validate_routeros_r0_command(command)
    if _R0_FORBIDDEN_SHELL_SYNTAX.search(command):
        raise ValueError("R0 read-only command contains forbidden shell syntax")
    segments = [segment.strip() for segment in command.split("|")]
    for segment in segments:
        try:
            parts = shlex.split(segment)
        except ValueError as exc:
            raise ValueError("R0 read-only command cannot be parsed") from exc
        if not parts or parts[0] not in _R0_ALLOWED_COMMANDS:
            raise ValueError("R0 read-only command is outside the allowed command set")
        if parts[0] == "command" and (len(parts) != 3 or parts[1] != "-v"):
            raise ValueError("R0 read-only command may only use command -v")
        if parts[0] == "systemctl" and (len(parts) < 2 or parts[1] not in {"is-active", "is-enabled", "status", "show", "list-units", "list-unit-files"}):
            raise ValueError("R0 read-only systemctl action is not allowed")
        if parts[0] == "find" and any(
            token in {"-delete", "-exec", "-execdir", "-ok", "-okdir", "-fls", "-fprint", "-fprint0"}
            for token in parts[1:]
        ):
            raise ValueError("R0 read-only find action is not allowed")
        if parts[0] == "journalctl" and any(
            token.startswith(("--vacuum", "--rotate", "--flush", "--sync"))
            for token in parts[1:]
        ):
            raise ValueError("R0 read-only journalctl action is not allowed")
        if parts[0] == "ip" and any(
            token in {"add", "delete", "del", "replace", "change", "set", "flush"}
            for token in parts[1:]
        ):
            raise ValueError("R0 read-only ip action is not allowed")
    return command


def _is_routeros_target(*, asset_platform_id: str | None, asset_os_type: str | None) -> bool:
    normalized_os = re.sub(r"[^a-z0-9]+", "", str(asset_os_type or "").lower())
    normalized_platform = re.sub(r"[^a-z0-9]+", "", str(asset_platform_id or "").lower())
    return normalized_os in {"routeros", "routeos", "mikrotikrouteros"} or normalized_platform == "routeros"


def _validate_routeros_r0_command(command: str) -> str:
    if _ROUTEROS_R0_FORBIDDEN_SYNTAX.search(command):
        raise ValueError("R0 RouterOS read-only command contains forbidden syntax")
    try:
        parts = shlex.split(command)
    except ValueError as exc:
        raise ValueError("R0 RouterOS read-only command cannot be parsed") from exc
    lowered = [part.lower() for part in parts]
    if "print" not in lowered:
        raise ValueError("R0 RouterOS read-only command must use print")
    print_index = lowered.index("print")
    if print_index < 1 or lowered.count("print") != 1:
        raise ValueError("R0 RouterOS read-only command has an invalid menu path")
    menu_parts = [part.strip("/") for part in lowered[:print_index]]
    menu_path = "/" + "/".join(part for part in menu_parts if part)
    if menu_path not in _ROUTEROS_R0_PRINT_PATHS:
        raise ValueError("R0 RouterOS read-only command is outside the allowed menu set")
    print_tokens = lowered[print_index + 1 :]
    if any(
        token in _ROUTEROS_R0_FORBIDDEN_PRINT_TOKENS
        or token.startswith("file=")
        or "sensitive" in token
        for token in print_tokens
    ):
        raise ValueError("R0 RouterOS read-only command contains a write or sensitive option")
    return command


def _safe_codex_output(value: str) -> str:
    redacted = redact_secret_material(str(value or ""))[:16000]
    try:
        assert_no_secret_material(redacted, path="codex_shell.output")
    except ValueError:
        return "[输出包含疑似凭据，已隐藏]"
    return redacted


if __name__ == "__main__":
    serve_stdio()


__all__ = [
    "MCPBoundContext",
    "SmartOpsMCPGateway",
    "serve_stdio",
    "validate_codex_shell_command",
]
