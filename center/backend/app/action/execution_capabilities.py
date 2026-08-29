from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Literal
import re
import shlex

from aiops_common.crypto import canonical_json, sha256_hex
from aiops_common.playbooks import PlaybookError, validate_network_target
from aiops_common.safe_text import assert_no_secret_material
from center.backend.app.action.playbook_executor import CommandResult
from pydantic import BaseModel, ConfigDict, Field


ExecutionPhase = Literal["precheck", "execute", "postcheck"]
CODEX_AGENT_TOOL_NAME = "codex.agent.v1"
CODEX_SHELL_TOOL_NAME = "host.shell.v1"
CODEX_EXECUTION_TOOL_NAMES = (CODEX_SHELL_TOOL_NAME, "execution.verify.v1")


class ExecutionCapabilityError(ValueError):
    pass


class ExecutionToolApprovalSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["execution_tool_v1"] = "execution_tool_v1"
    execution_task_id: str
    plan_id: str
    plan_hash: str
    tool_name: str
    tool_definition_hash: str
    validated_params: dict[str, str]
    params_hash: str
    asset_ids: list[str] = Field(min_length=1)
    risk_level: Literal["R0", "R1", "R2"]


class CodexAgentApprovalSnapshot(BaseModel):
    """Immutable authorization boundary for phase-three Codex execution."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["codex_agent_v1"] = "codex_agent_v1"
    execution_task_id: str
    plan_id: str
    plan_hash: str
    asset_ids: list[str] = Field(min_length=1)
    risk_level: Literal["R0", "R1", "R2"]
    max_privilege: Literal["read", "controlled_write", "privileged"]


@dataclass(frozen=True)
class CapabilityCommand:
    phase: ExecutionPhase
    command: str
    timeout_seconds: int
    expected_stdout: str | None = None


@dataclass(frozen=True)
class ExecutionCapability:
    tool_name: str
    name: str
    description: str
    asset_types: tuple[str, ...]
    risk_level: Literal["R0", "R1", "R2", "R3"]
    required_privilege: Literal["read", "controlled_write"]
    parameter_schema: dict[str, dict[str, Any]]
    command_builder: Callable[[dict[str, str]], tuple[CapabilityCommand, ...]]

    @property
    def is_read_only(self) -> bool:
        return self.required_privilege == "read"

    @property
    def requires_approval(self) -> bool:
        return self.risk_level in {"R1", "R2"}

    @property
    def definition_hash(self) -> str:
        sample_params = {
            key: str(spec.get("example") or spec.get("default") or "")
            for key, spec in self.parameter_schema.items()
        }
        payload = {
            "tool_name": self.tool_name,
            "name": self.name,
            "description": self.description,
            "asset_types": list(self.asset_types),
            "risk_level": self.risk_level,
            "required_privilege": self.required_privilege,
            "parameter_schema": self.parameter_schema,
            "commands": [
                {
                    "phase": item.phase,
                    "command": item.command,
                    "timeout_seconds": item.timeout_seconds,
                    "expected_stdout": item.expected_stdout,
                }
                for item in self.command_builder(sample_params)
            ],
        }
        return sha256_hex(canonical_json(payload))

    def validate_params(self, params: dict[str, Any]) -> dict[str, str]:
        if set(params) - set(self.parameter_schema):
            raise ExecutionCapabilityError("执行工具参数包含未注册字段")
        validated: dict[str, str] = {}
        for name, spec in self.parameter_schema.items():
            raw = params.get(name, spec.get("default"))
            if raw is None or str(raw) == "":
                raise ExecutionCapabilityError(f"执行工具缺少参数: {name}")
            value = str(raw)
            kind = str(spec.get("type") or "string")
            if kind == "enum":
                allowed = {str(item) for item in (spec.get("allowed") or [])}
                if value not in allowed:
                    raise ExecutionCapabilityError(f"执行工具参数不在允许范围: {name}")
            elif kind == "network_target":
                try:
                    value = validate_network_target(value)
                except PlaybookError as exc:
                    raise ExecutionCapabilityError(str(exc)) from exc
            elif kind == "absolute_path":
                value = _validate_absolute_path(value)
            else:
                raise ExecutionCapabilityError(f"未知的执行工具参数类型: {kind}")
            validated[name] = value
        return validated

    def render_commands(self, params: dict[str, Any]) -> tuple[CapabilityCommand, ...]:
        return self.command_builder(self.validate_params(params))


def _fixed_commands(*commands: CapabilityCommand) -> Callable[[dict[str, str]], tuple[CapabilityCommand, ...]]:
    return lambda _params: commands


def _filesystem_commands(params: dict[str, str]) -> tuple[CapabilityCommand, ...]:
    path = shlex.quote(params["path"])
    return (
        CapabilityCommand(
            phase="execute",
            command=f"find {path} -mindepth 1 -maxdepth 1 -printf '%f\\n'",
            timeout_seconds=15,
        ),
    )


def _ping_commands(params: dict[str, str]) -> tuple[CapabilityCommand, ...]:
    target = shlex.quote(params["target"])
    return (
        CapabilityCommand("precheck", "command -v ping", 5),
        CapabilityCommand("execute", f"ping -n -c 4 -W 3 -- {target}", 20),
    )


_CAPABILITIES = (
    ExecutionCapability(
        tool_name="host.disk_usage.v1",
        name="查看文件系统使用量",
        description="读取目标 Linux 主机各文件系统的容量、使用量和使用率",
        asset_types=("host_linux", "nginx", "caddy"),
        risk_level="R0",
        required_privilege="read",
        parameter_schema={},
        command_builder=_fixed_commands(
            CapabilityCommand("precheck", "command -v df", 5),
            CapabilityCommand("execute", "df -P -h", 15),
        ),
    ),
    ExecutionCapability(
        tool_name="host.filesystem_list.v1",
        name="查看目录内容",
        description="列出目标 Linux 主机指定绝对路径下的一级文件和目录",
        asset_types=("host_linux", "nginx", "caddy"),
        risk_level="R0",
        required_privilege="read",
        parameter_schema={"path": {"type": "absolute_path", "example": "/root"}},
        command_builder=_filesystem_commands,
    ),
    ExecutionCapability(
        tool_name="host.network_latency.v1",
        name="检测网络延迟",
        description="从目标 Linux 主机向获批 IP 或域名执行四次 Ping 检查",
        asset_types=("host_linux", "nginx", "caddy"),
        risk_level="R1",
        required_privilege="read",
        parameter_schema={
            "target": {"type": "network_target", "example": "example.com"},
        },
        command_builder=_ping_commands,
    ),
    ExecutionCapability(
        tool_name="nginx.config_test.v1",
        name="检测 Nginx 配置",
        description="检测 Nginx 配置并读取服务状态",
        asset_types=("host_linux", "nginx"),
        risk_level="R1",
        required_privilege="read",
        parameter_schema={},
        command_builder=_fixed_commands(
            CapabilityCommand("precheck", "command -v nginx", 5),
            CapabilityCommand("execute", "nginx -t", 10),
            CapabilityCommand("postcheck", "systemctl is-active nginx", 5, "active"),
        ),
    ),
    ExecutionCapability(
        tool_name="nginx.reload.v1",
        name="重载 Nginx",
        description="检测配置后重载 Nginx，并验证服务状态",
        asset_types=("host_linux", "nginx"),
        risk_level="R1",
        required_privilege="controlled_write",
        parameter_schema={},
        command_builder=_fixed_commands(
            CapabilityCommand("precheck", "command -v nginx", 5),
            CapabilityCommand("precheck", "nginx -t", 10),
            CapabilityCommand("execute", "systemctl reload nginx", 15),
            CapabilityCommand("postcheck", "systemctl is-active nginx", 5, "active"),
        ),
    ),
    ExecutionCapability(
        tool_name="caddy.config_test.v1",
        name="检测 Caddy 配置",
        description="检测固定路径的 Caddy 配置并读取服务状态",
        asset_types=("host_linux", "caddy"),
        risk_level="R1",
        required_privilege="read",
        parameter_schema={},
        command_builder=_fixed_commands(
            CapabilityCommand("precheck", "command -v caddy", 5),
            CapabilityCommand("execute", "caddy validate --config /etc/caddy/Caddyfile", 10),
            CapabilityCommand("postcheck", "systemctl is-active caddy", 5, "active"),
        ),
    ),
    ExecutionCapability(
        tool_name="caddy.reload.v1",
        name="重载 Caddy",
        description="检测配置后重载 Caddy，并验证服务状态",
        asset_types=("host_linux", "caddy"),
        risk_level="R1",
        required_privilege="controlled_write",
        parameter_schema={},
        command_builder=_fixed_commands(
            CapabilityCommand("precheck", "command -v caddy", 5),
            CapabilityCommand("precheck", "caddy validate --config /etc/caddy/Caddyfile", 10),
            CapabilityCommand("execute", "systemctl reload caddy", 15),
            CapabilityCommand("postcheck", "systemctl is-active caddy", 5, "active"),
        ),
    ),
)
_BY_TOOL_NAME = {item.tool_name: item for item in _CAPABILITIES}
_LEGACY_PLAYBOOK_TO_TOOL = {
    "host_disk_usage": "host.disk_usage.v1",
    "host_ping_check": "host.network_latency.v1",
    "nginx_config_test": "nginx.config_test.v1",
    "nginx_reload": "nginx.reload.v1",
    "caddy_config_test": "caddy.config_test.v1",
    "caddy_reload": "caddy.reload.v1",
}


def normalize_execution_tool_name(value: str) -> str:
    return _LEGACY_PLAYBOOK_TO_TOOL.get(value, value)


def get_execution_capability(tool_name: str) -> ExecutionCapability:
    tool_name = normalize_execution_tool_name(tool_name)
    try:
        return _BY_TOOL_NAME[tool_name]
    except KeyError as exc:
        raise ExecutionCapabilityError(f"执行工具未注册: {tool_name}") from exc


def build_execution_tool_snapshot(
    *,
    execution_task_id: str,
    plan_id: str,
    plan_hash: str,
    tool_name: str,
    params: dict[str, Any],
    asset_ids: list[str],
    risk_level: Literal["R0", "R1", "R2"],
) -> ExecutionToolApprovalSnapshot:
    capability = get_execution_capability(tool_name)
    validated = capability.validate_params(params)
    assert_no_secret_material(validated, path="execution_tool_snapshot.params")
    return ExecutionToolApprovalSnapshot(
        execution_task_id=execution_task_id,
        plan_id=plan_id,
        plan_hash=plan_hash,
        tool_name=tool_name,
        tool_definition_hash=capability.definition_hash,
        validated_params=validated,
        params_hash=sha256_hex(canonical_json(validated)),
        asset_ids=list(asset_ids),
        risk_level=risk_level,
    )


def verify_execution_tool_snapshot(
    snapshot: ExecutionToolApprovalSnapshot,
    *,
    plan_id: str,
    plan_hash: str,
    params: dict[str, Any],
) -> ExecutionCapability:
    if snapshot.plan_id != plan_id or snapshot.plan_hash != plan_hash:
        raise ExecutionCapabilityError("审批快照与当前不可变计划不一致")
    capability = get_execution_capability(snapshot.tool_name)
    if capability.definition_hash != snapshot.tool_definition_hash:
        raise ExecutionCapabilityError("审批后执行工具定义已发生变化")
    validated = capability.validate_params(params)
    if sha256_hex(canonical_json(validated)) != snapshot.params_hash:
        raise ExecutionCapabilityError("审批后执行工具参数已发生变化")
    if validated != snapshot.validated_params:
        raise ExecutionCapabilityError("审批快照中的执行工具参数不一致")
    return capability


def list_execution_capability_metadata() -> list[dict[str, Any]]:
    return [
        {
            "tool_name": item.tool_name,
            "name": item.name,
            "description": item.description,
            "asset_types": list(item.asset_types),
            "risk_level": item.risk_level,
            "risk_label": f"{item.risk_level} 风险",
            "requires_approval": item.requires_approval,
            "is_read_only": item.is_read_only,
            "required_privilege": item.required_privilege,
            "definition_hash": item.definition_hash,
            "parameter_schema": item.parameter_schema,
        }
        for item in _CAPABILITIES
    ]


def list_planning_capability_metadata() -> list[dict[str, Any]]:
    """Return specialized tools plus the general phase-three Codex executor."""

    return [
        *list_execution_capability_metadata(),
        {
            "tool_name": CODEX_AGENT_TOOL_NAME,
            "name": "Codex Agent 通用执行",
            "description": "在风险评估和授权完成后，由 Codex Agent 使用获批工具集完成任务",
            "asset_types": ["*"],
            "risk_level": "dynamic",
            "risk_label": "按任务评估",
            "requires_approval": False,
            "is_read_only": False,
            "required_privilege": "dynamic",
            "definition_hash": sha256_hex(CODEX_AGENT_TOOL_NAME),
            "parameter_schema": {},
        },
    ]


def codex_agent_baseline(description: str) -> tuple[Literal["R0", "R1", "R2", "R3"], str]:
    """Compute the deterministic floor before model risk advice is applied."""

    normalized = " ".join(description.strip().casefold().split())
    r3_tokens = (
        "rm -rf", "格式化", "mkfs", "清空数据", "删除数据", "销毁", "恢复出厂",
        "drop database", "truncate table",
    )
    if any(token in normalized for token in r3_tokens):
        return "R3", "privileged"
    r2_tokens = (
        "重启系统", "关机", "reboot", "shutdown", "防火墙", "iptables", "nftables",
        "路由表", "用户权限", "修改密码", "sudoers", "安装软件", "卸载软件",
    )
    if any(token in normalized for token in r2_tokens):
        return "R2", "privileged"
    r1_tokens = (
        "修改", "写入", "创建", "删除", "更新", "安装", "卸载", "重启", "停止",
        "启动", "重载", "reload", "restart", "stop ", "start ", "enable", "disable",
        "chmod", "chown", "kill ", "mv ", "cp ", "touch ", "mkdir ",
    )
    if any(token in normalized for token in r1_tokens):
        return "R1", "controlled_write"
    read_tokens = (
        "查看", "查询", "检查", "获取", "显示", "列出", "读取", "状态", "延时", "连通性",
        "status", "show", "list", "read", "inspect", "check", "usage", "ping",
    )
    if any(token in normalized for token in read_tokens):
        return "R0", "read"
    # Ambiguous operations never fall through to automatic R0 authorization.
    return "R1", "controlled_write"


def build_codex_agent_snapshot(
    *,
    execution_task_id: str,
    plan_id: str,
    plan_hash: str,
    asset_ids: list[str],
    risk_level: Literal["R0", "R1", "R2"],
    max_privilege: Literal["read", "controlled_write", "privileged"],
) -> CodexAgentApprovalSnapshot:
    return CodexAgentApprovalSnapshot(
        execution_task_id=execution_task_id,
        plan_id=plan_id,
        plan_hash=plan_hash,
        asset_ids=list(asset_ids),
        risk_level=risk_level,
        max_privilege=max_privilege,
    )


def verify_codex_agent_snapshot(
    snapshot: CodexAgentApprovalSnapshot,
    *,
    plan_id: str,
    plan_hash: str,
    asset_ids: list[str],
    max_privilege: str,
) -> None:
    if snapshot.plan_id != plan_id or snapshot.plan_hash != plan_hash:
        raise ExecutionCapabilityError("Codex Agent 审批快照与当前计划不一致")
    if sorted(snapshot.asset_ids) != sorted(asset_ids):
        raise ExecutionCapabilityError("Codex Agent 审批快照的资产范围已变化")
    if snapshot.max_privilege != max_privilege:
        raise ExecutionCapabilityError("Codex Agent 审批后的权限范围已变化")


def is_codex_agent_tool(tool_name: str | None) -> bool:
    return tool_name == CODEX_AGENT_TOOL_NAME


def execute_capability(
    tool_name: str,
    *,
    params: dict[str, Any],
    executor: Callable[[str, int], CommandResult],
    phase_callback: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    capability = get_execution_capability(tool_name)
    results: list[CommandResult] = []
    for step in capability.render_commands(params):
        if phase_callback is not None:
            phase_callback(step.phase)
        result = executor(step.command, step.timeout_seconds)
        results.append(result)
        if result.exit_code != 0:
            break
        if step.expected_stdout is not None and result.stdout.strip() != step.expected_stdout:
            results[-1] = CommandResult(
                command=step.command,
                stdout=result.stdout,
                stderr="执行结果未满足获批工具的验证条件",
                exit_code=1,
            )
            break
    return {
        "status": "success" if results and all(item.exit_code == 0 for item in results) else "failed",
        "steps": [item.__dict__ for item in results],
    }


def _validate_absolute_path(value: str) -> str:
    if len(value) > 255 or not value.startswith("/"):
        raise ExecutionCapabilityError("目录路径必须是长度不超过 255 的绝对路径")
    if value != "/" and value.endswith("/"):
        value = value.rstrip("/")
    if "//" in value or any(part in {"", ".."} for part in value.split("/")[1:]):
        raise ExecutionCapabilityError("目录路径不能包含空段或上级目录")
    if not re.fullmatch(r"/[A-Za-z0-9._/-]*", value):
        raise ExecutionCapabilityError("目录路径包含不允许的字符")
    return value


__all__ = [
    "CapabilityCommand",
    "ExecutionCapability",
    "ExecutionCapabilityError",
    "ExecutionToolApprovalSnapshot",
    "build_execution_tool_snapshot",
    "execute_capability",
    "get_execution_capability",
    "list_execution_capability_metadata",
    "normalize_execution_tool_name",
    "verify_execution_tool_snapshot",
]
