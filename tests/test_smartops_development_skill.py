from __future__ import annotations

import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CHECKER = ROOT / ".agents/skills/smartops-development/scripts/check_agent_invariants.py"


def _write_migration(versions: Path, revision: str, down_revision: str | None) -> None:
    versions.mkdir(parents=True, exist_ok=True)
    (versions / f"{revision}.py").write_text(
        f"revision = {revision!r}\ndown_revision = {down_revision!r}\n",
        encoding="utf-8",
    )


def _write_valid_fixture(root: Path) -> None:
    _write_migration(root / "center/backend/alembic/versions", "center_head", None)
    _write_migration(root / "cloud/backend/alembic/versions", "cloud_head", None)
    runtime = root / "center/backend/app/agents/worker.py"
    runtime.parent.mkdir(parents=True, exist_ok=True)
    runtime.write_text('queue_name="agent-runtime"\n', encoding="utf-8")
    actions = root / "center/backend/app/worker/actions.py"
    actions.parent.mkdir(parents=True, exist_ok=True)
    actions.write_text('queue_name="agent-actions"\n', encoding="utf-8")
    approval = root / "center/backend/app/agents/approval.py"
    approval.write_text(
        'if runtime_session.runtime_mode != "active":\n    raise ValueError\n',
        encoding="utf-8",
    )
    execution = root / "center/backend/app/agents/execution.py"
    execution.write_text(
        'if runtime_session.runtime_mode != "active":\n    raise ValueError\n',
        encoding="utf-8",
    )
    modes = root / "center/backend/app/agents/modes.py"
    modes.write_text(
        'def action_agents_take_over(mode):\n    return mode == "active"\n',
        encoding="utf-8",
    )
    compose = root / "deploy/docker-compose/docker-compose.center.yaml"
    compose.parent.mkdir(parents=True, exist_ok=True)
    compose.write_text(
        "services:\n"
        "  center-agent-runtime:\n"
        "    command: [dramatiq, worker, --queues, agent-runtime]\n"
        "  center-agent-actions:\n"
        "    command: [dramatiq, actions, --queues, agent-actions]\n",
        encoding="utf-8",
    )


def _run_checker(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CHECKER), "--root", str(root)],
        check=False,
        capture_output=True,
        text=True,
    )


def test_checker_rejects_multiple_alembic_heads(tmp_path: Path) -> None:
    _write_valid_fixture(tmp_path)
    _write_migration(
        tmp_path / "center/backend/alembic/versions",
        "second_center_head",
        None,
    )

    result = _run_checker(tmp_path)

    assert result.returncode == 1
    assert "Center Alembic heads" in result.stdout


def test_checker_rejects_queue_without_deployed_consumer(tmp_path: Path) -> None:
    _write_valid_fixture(tmp_path)
    compose = tmp_path / "deploy/docker-compose/docker-compose.center.yaml"
    compose.write_text("services: {}\n", encoding="utf-8")

    result = _run_checker(tmp_path)

    assert result.returncode == 1
    assert "agent-runtime" in result.stdout
    assert "consumer" in result.stdout


def test_checker_rejects_diagnosis_mode_for_action_agents(tmp_path: Path) -> None:
    _write_valid_fixture(tmp_path)
    approval = tmp_path / "center/backend/app/agents/approval.py"
    approval.write_text(
        'if runtime_session.runtime_mode != "active":\n'
        "    raise ValueError\n"
        'if runtime_session.runtime_mode in {"diagnosis", "active"}:\n'
        "    perform_action()\n",
        encoding="utf-8",
    )

    result = _run_checker(tmp_path)

    assert result.returncode == 1
    assert "approval.py" in result.stdout
    assert "active only" in result.stdout


def test_checker_accepts_current_repository() -> None:
    result = _run_checker(ROOT)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "SmartOps agent invariants: OK" in result.stdout


def test_repository_skill_is_discoverable_by_multiple_tools() -> None:
    skill = ROOT / ".agents/skills/smartops-development/SKILL.md"
    agents = ROOT / "AGENTS.md"
    claude = ROOT / "CLAUDE.md"

    assert skill.is_file()
    assert agents.is_file()
    assert "smartops-development" in agents.read_text(encoding="utf-8")
    assert "smartops-development" in claude.read_text(encoding="utf-8")


def test_development_skill_requires_dsh_decision_review() -> None:
    checklist = (
        ROOT
        / ".agents/skills/smartops-development/references/architecture-checklist.md"
    ).read_text(encoding="utf-8")

    assert "docs/research/dsh/decision-matrix.md" in checklist
    assert "DSH remains a research reference" in checklist
