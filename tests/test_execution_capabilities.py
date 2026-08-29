from __future__ import annotations

import pytest

from aiops_common.agent_contracts import ExecutionTaskPlan
from center.backend.app.action.execution_capabilities import (
    ExecutionCapabilityError,
    get_execution_capability,
    execute_capability,
    list_execution_capability_metadata,
)
from center.backend.app.action.playbook_executor import CommandResult


def test_execution_plan_selects_registered_tool_without_playbook() -> None:
    plan = ExecutionTaskPlan(
        outcome="planned",
        asset_id="asset_000001",
        objective="查看目标主机 root 目录",
        details=["列出 /root 目录中的文件和子目录"],
        tool_name="host.filesystem_list.v1",
    )

    assert plan.tool_name == "host.filesystem_list.v1"
    assert plan.playbook_id is None


def test_execution_capability_catalog_contains_directory_listing_tool() -> None:
    catalog = {
        str(item["tool_name"]): item
        for item in list_execution_capability_metadata()
    }

    tool = catalog["host.filesystem_list.v1"]
    assert tool["risk_level"] == "R0"
    assert tool["is_read_only"] is True
    assert "host_linux" in tool["asset_types"]


def test_directory_listing_tool_freezes_and_renders_validated_path() -> None:
    capability = get_execution_capability("host.filesystem_list.v1")

    params = capability.validate_params({"path": "/root"})
    commands = capability.render_commands(params)

    assert params == {"path": "/root"}
    assert [command.command for command in commands] == [
        "find /root -mindepth 1 -maxdepth 1 -printf '%f\\n'"
    ]


@pytest.mark.parametrize("path", ["root", "/root;id", "/root/../etc", "/tmp/$HOME"])
def test_directory_listing_tool_rejects_unfrozen_or_shell_paths(path: str) -> None:
    capability = get_execution_capability("host.filesystem_list.v1")

    with pytest.raises(ExecutionCapabilityError):
        capability.validate_params({"path": path})


def test_registered_capability_executes_only_its_frozen_commands() -> None:
    calls: list[tuple[str, int]] = []

    def executor(command: str, timeout: int) -> CommandResult:
        calls.append((command, timeout))
        return CommandResult(command, "file-a\ndir-b\n", "", 0)

    result = execute_capability(
        "host.filesystem_list.v1",
        params={"path": "/root"},
        executor=executor,
    )

    assert result["status"] == "success"
    assert calls == [("find /root -mindepth 1 -maxdepth 1 -printf '%f\\n'", 15)]
