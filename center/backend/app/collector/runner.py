from __future__ import annotations

import gzip
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from aiops_common.crypto import sha256_hex
from aiops_common.rules import LogEvent


@dataclass(frozen=True)
class CommandOutput:
    stdout: str
    stderr: str
    exit_code: int


@dataclass(frozen=True)
class CollectedLogEvent(LogEvent):
    asset_type: str = ""
    raw_block_path: str = ""
    fingerprint: str = ""
    collection_run_id: str = ""


@dataclass(frozen=True)
class CollectionResult:
    collection_run_id: str
    asset_id: str
    status: str
    events: list[CollectedLogEvent]
    command_count: int
    failed_command_count: int
    error_summary: str | None = None


@dataclass(frozen=True)
class RawLogCleanupResult:
    deleted_files: int = 0
    deleted_directories: int = 0


SSHCommandExecutor = Callable[[str, str, int], CommandOutput]


class FileRawLogStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    def write_command_output(
        self,
        collection_run_id: str,
        asset_id: str,
        asset_type: str,
        source_type: str,
        stdout: str,
        stderr: str,
    ) -> list[CollectedLogEvent]:
        run_dir = self.root / _safe_path_segment(collection_run_id) / _safe_path_segment(asset_id)
        run_dir.mkdir(parents=True, exist_ok=True)
        raw_path = run_dir / f"{_safe_path_segment(source_type)}.gz"
        raw_payload = _combine_output(stdout, stderr)
        with gzip.open(raw_path, "wt", encoding="utf-8") as raw_file:
            raw_file.write(raw_payload)

        fingerprint = sha256_hex(f"{asset_id}:{source_type}:{raw_payload}")
        timestamp = datetime.now(timezone.utc)
        lines = [line for line in raw_payload.splitlines() if line.strip()]
        if not lines:
            lines = [""]
        return [
            CollectedLogEvent(
                event_id=f"evt_{sha256_hex(f'{collection_run_id}:{asset_id}:{source_type}:{index}')[:60]}",
                asset_id=asset_id,
                asset_type=asset_type,
                source_type=source_type,
                timestamp=timestamp,
                severity=_infer_severity(line),
                message=line,
                raw_block_path=str(raw_path),
                fingerprint=fingerprint,
                collection_run_id=collection_run_id,
            )
            for index, line in enumerate(lines, start=1)
        ]

    def cleanup_expired(self, retention_days: int, now: datetime | None = None) -> RawLogCleanupResult:
        root = self.root.absolute()
        if root.is_symlink():
            raise ValueError("raw log root must not be a symbolic link")
        if not root.exists():
            return RawLogCleanupResult()

        cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=retention_days)
        deleted_files, deleted_directories = _cleanup_raw_directory(root, root, cutoff.timestamp())
        return RawLogCleanupResult(
            deleted_files=deleted_files,
            deleted_directories=deleted_directories,
        )


class StaticTemplateCollector:
    def __init__(self, raw_log_store: FileRawLogStore, executor: SSHCommandExecutor) -> None:
        self.raw_log_store = raw_log_store
        self.executor = executor

    def run_template(
        self,
        collection_run_id: str,
        asset_id: str,
        asset_type: str,
        template: dict[str, Any],
    ) -> CollectionResult:
        events: list[CollectedLogEvent] = []
        failed_command_count = 0
        commands = list(template.get("commands") or [])
        for command_spec in commands:
            command = str(command_spec["command"])
            timeout = int(command_spec.get("timeout", 30))
            source_type = str(command_spec["source_type"])
            output = self.executor(asset_id, command, timeout)
            if output.exit_code != 0:
                failed_command_count += 1
            events.extend(
                self.raw_log_store.write_command_output(
                    collection_run_id=collection_run_id,
                    asset_id=asset_id,
                    asset_type=asset_type,
                    source_type=source_type,
                    stdout=output.stdout,
                    stderr=output.stderr,
                )
            )

        if failed_command_count == 0:
            status = "success"
        elif failed_command_count == len(commands):
            status = "failed"
        else:
            status = "partial_failure"
        return CollectionResult(
            collection_run_id=collection_run_id,
            asset_id=asset_id,
            status=status,
            events=events,
            command_count=len(commands),
            failed_command_count=failed_command_count,
            error_summary=(
                f"{asset_id}: {failed_command_count}/{len(commands)} commands failed"
                if failed_command_count
                else None
            ),
        )


def _safe_path_segment(identifier: str) -> str:
    sanitized = re.sub(r"[^A-Za-z0-9._-]", "_", identifier).strip(".")
    if not sanitized:
        sanitized = "unknown"
    max_length = 80
    suffix = f"-{sha256_hex(identifier)[:12]}"
    sanitized = sanitized[: max_length - len(suffix)]
    return f"{sanitized}{suffix}"


def _cleanup_raw_directory(path: Path, root: Path, cutoff_timestamp: float) -> tuple[int, int]:
    deleted_files = 0
    deleted_directories = 0
    with os.scandir(path) as entries:
        children = list(entries)

    for child in children:
        child_path = Path(child.path)
        if not child_path.absolute().is_relative_to(root) or child.is_symlink():
            continue
        if child.is_dir(follow_symlinks=False):
            files, directories = _cleanup_raw_directory(child_path, root, cutoff_timestamp)
            deleted_files += files
            deleted_directories += directories
            try:
                child_path.rmdir()
            except OSError:
                pass
            else:
                deleted_directories += 1
        elif child.name.endswith(".gz") and child.is_file(follow_symlinks=False):
            if child.stat(follow_symlinks=False).st_mtime < cutoff_timestamp:
                child_path.unlink()
                deleted_files += 1

    return deleted_files, deleted_directories


def _combine_output(stdout: str, stderr: str) -> str:
    if not stdout:
        return stderr
    if not stderr:
        return stdout
    separator = "" if stdout.endswith("\n") else "\n"
    return f"{stdout}{separator}{stderr}"


def _infer_severity(message: str) -> str:
    lower = message.lower()
    if any(token in lower for token in ("error", "failed", "timeout", "panic", "critical")):
        return "error"
    if any(token in lower for token in ("warn", "denied")):
        return "warning"
    return "info"
