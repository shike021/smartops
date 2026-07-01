from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CommandResult:
    command: str
    stdout: str
    stderr: str
    exit_code: int


def summarize_action_results(results: list[CommandResult]) -> dict[str, object]:
    return {
        "status": "success" if all(result.exit_code == 0 for result in results) else "failed",
        "steps": [result.__dict__ for result in results],
    }

