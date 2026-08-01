#!/usr/bin/env python3
"""Check SmartOps architecture invariants without importing application code."""

from __future__ import annotations

import argparse
import ast
import re
import sys
from pathlib import Path


QUEUE_PATTERN = re.compile(r"queue_name\s*=\s*['\"]([A-Za-z0-9_-]+)['\"]")


def _assignment_value(tree: ast.AST, name: str) -> object:
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            targets = node.targets
            value = node.value
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
            value = node.value
        else:
            continue
        if any(isinstance(target, ast.Name) and target.id == name for target in targets):
            return ast.literal_eval(value)
    raise ValueError(f"missing {name}")


def _migration_errors(root: Path, service: str) -> list[str]:
    versions = root / service.lower() / "backend/alembic/versions"
    revisions: dict[str, object] = {}
    errors: list[str] = []
    for path in sorted(versions.glob("*.py")):
        if path.name == "__init__.py":
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            revision = _assignment_value(tree, "revision")
            down_revision = _assignment_value(tree, "down_revision")
        except (SyntaxError, ValueError) as exc:
            errors.append(f"{service} migration {path.name} cannot be parsed: {exc}")
            continue
        if not isinstance(revision, str):
            errors.append(f"{service} migration {path.name} has invalid revision")
            continue
        if revision in revisions:
            errors.append(f"{service} duplicate Alembic revision: {revision}")
        revisions[revision] = down_revision

    referenced: set[str] = set()
    for down_revision in revisions.values():
        if isinstance(down_revision, str):
            referenced.add(down_revision)
        elif isinstance(down_revision, (tuple, list)):
            referenced.update(item for item in down_revision if isinstance(item, str))
    heads = sorted(set(revisions) - referenced)
    if len(heads) != 1:
        errors.append(f"{service} Alembic heads must be exactly one; found {heads}")
    unknown = sorted(referenced - set(revisions))
    if unknown:
        errors.append(f"{service} Alembic down_revision references are missing: {unknown}")
    return errors


def _queue_errors(root: Path) -> list[str]:
    producers: set[str] = set()
    source_root = root / "center/backend/app"
    for path in source_root.rglob("*.py"):
        producers.update(QUEUE_PATTERN.findall(path.read_text(encoding="utf-8")))

    compose_text = "\n".join(
        path.read_text(encoding="utf-8")
        for path in sorted((root / "deploy/docker-compose").glob("*.yaml"))
    )
    errors: list[str] = []
    for queue in sorted(producers):
        consumer_pattern = re.compile(
            rf"--queues[^\n]{{0,40}}['\"]?{re.escape(queue)}\b"
        )
        if not consumer_pattern.search(compose_text):
            errors.append(f"queue {queue!r} has a producer but no deployed consumer")
    return errors


def _active_only_guard(path: Path) -> bool:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, SyntaxError):
        return False
    found_active_guard = False
    for node in ast.walk(tree):
        if not isinstance(node, ast.If):
            continue
        condition = ast.unparse(node.test)
        constants = {
            value.value
            for value in ast.walk(node.test)
            if isinstance(value, ast.Constant) and isinstance(value.value, str)
        }
        if "runtime_mode" not in condition:
            continue
        if "diagnosis" in constants:
            return False
        if "active" in constants:
            found_active_guard = True
    return found_active_guard


def _action_mode_errors(root: Path) -> list[str]:
    errors: list[str] = []
    agents = root / "center/backend/app/agents"
    for name in ("approval.py", "execution.py"):
        path = agents / name
        if not _active_only_guard(path):
            errors.append(f"{name} must enforce active only runtime takeover")

    modes = agents / "modes.py"
    try:
        tree = ast.parse(modes.read_text(encoding="utf-8"), filename=str(modes))
    except (OSError, SyntaxError):
        tree = None
    valid_helper = False
    if tree is not None:
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "action_agents_take_over":
                constants = {
                    value.value
                    for value in ast.walk(node)
                    if isinstance(value, ast.Constant) and isinstance(value.value, str)
                }
                valid_helper = "active" in constants and "diagnosis" not in constants
                break
    if not valid_helper:
        errors.append("modes.py action_agents_take_over must allow active only")
    return errors


def check(root: Path) -> list[str]:
    return [
        *_migration_errors(root, "Center"),
        *_migration_errors(root, "Cloud"),
        *_queue_errors(root),
        *_action_mode_errors(root),
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parents[4],
        help="SmartOps repository root",
    )
    args = parser.parse_args()
    errors = check(args.root.resolve())
    if errors:
        for error in errors:
            print(f"ERROR: {error}")
        return 1
    print("SmartOps agent invariants: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
