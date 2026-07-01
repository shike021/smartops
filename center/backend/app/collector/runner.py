from __future__ import annotations

import gzip
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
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
        run_dir = self.root / collection_run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        raw_path = run_dir / f"{source_type}.gz"
        raw_payload = stdout if stdout else stderr
        with gzip.open(raw_path, "wt", encoding="utf-8") as raw_file:
            raw_file.write(raw_payload)

        fingerprint = sha256_hex(f"{asset_id}:{source_type}:{raw_payload}")
        timestamp = datetime.now(timezone.utc)
        lines = [line for line in raw_payload.splitlines() if line.strip()]
        if not lines:
            lines = [""]
        return [
            CollectedLogEvent(
                event_id=f"{collection_run_id}_{source_type}_{index}",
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

        status = "success" if failed_command_count == 0 else "partial_failure"
        return CollectionResult(
            collection_run_id=collection_run_id,
            asset_id=asset_id,
            status=status,
            events=events,
            command_count=len(commands),
            failed_command_count=failed_command_count,
        )


def _infer_severity(message: str) -> str:
    lower = message.lower()
    if any(token in lower for token in ("error", "failed", "timeout", "panic", "critical")):
        return "error"
    if any(token in lower for token in ("warn", "denied")):
        return "warning"
    return "info"

