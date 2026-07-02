from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import yaml

from aiops_common.playbooks import PlaybookError, load_playbook


@dataclass(frozen=True)
class CommandResult:
    command: str
    stdout: str
    stderr: str
    exit_code: int


PlaybookCommandExecutor = Callable[[str, int], CommandResult]


class PlaybookExecutionError(ValueError):
    pass


def summarize_action_results(results: list[CommandResult]) -> dict[str, object]:
    return {
        "status": "success" if all(result.exit_code == 0 for result in results) else "failed",
        "steps": [result.__dict__ for result in results],
    }


def execute_playbook(
    playbook_id: str,
    params: dict[str, str],
    executor: PlaybookCommandExecutor,
    playbook_root: Path | None = None,
) -> dict[str, object]:
    playbook = _load_default_playbook(playbook_id, playbook_root=playbook_root)
    results: list[CommandResult] = []
    for step in [*playbook.precheck, *playbook.execute, *playbook.postcheck]:
        command = playbook.render_commands(params)[len(results)]
        result = executor(command, step.timeout)
        results.append(result)
        if result.exit_code != 0:
            break
    return summarize_action_results(results)


def unavailable_playbook_executor(command: str, timeout: int) -> CommandResult:
    return CommandResult(
        command=command,
        stdout="",
        stderr=f"Playbook SSH executor is not configured: {command}",
        exit_code=1,
    )


def _load_default_playbook(playbook_id: str, playbook_root: Path | None = None):
    root = playbook_root or Path(__file__).resolve().parents[4] / "playbooks"
    for path in root.glob("**/*.yaml"):
        raw = yaml.safe_load(path.read_text()) or {}
        if raw.get("id") != playbook_id:
            continue
        try:
            return load_playbook(raw, verify_signature=_verify_dev_signature)
        except PlaybookError as exc:
            raise PlaybookExecutionError(str(exc)) from exc
    raise PlaybookExecutionError(f"playbook not found: {playbook_id}")


def _verify_dev_signature(payload: dict[str, object], signature: str) -> bool:
    return signature == "dev-release-signature"
