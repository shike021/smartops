from __future__ import annotations

import gzip
from datetime import timezone

from aiops_common.rules import Incident
from center.backend.app.collector.runner import CommandOutput, FileRawLogStore, StaticTemplateCollector
from center.backend.app.collector.templates import NGINX_BASIC_COLLECT
from center.backend.app.services.incidents import build_incidents_from_log_events


def test_file_raw_log_store_writes_gzip_block_and_indexes_lines(tmp_path) -> None:
    store = FileRawLogStore(root=tmp_path)

    events = store.write_command_output(
        collection_run_id="run_001",
        asset_id="nginx-01",
        asset_type="nginx",
        source_type="nginx_error_log",
        stdout="2026/07/02 upstream timed out\n2026/07/02 connect failed\n",
        stderr="",
    )

    assert len(events) == 2
    assert events[0].asset_id == "nginx-01"
    assert events[0].source_type == "nginx_error_log"
    assert events[0].raw_block_path.endswith(".gz")
    assert events[0].fingerprint == events[1].fingerprint

    with gzip.open(tmp_path / "run_001" / "nginx_error_log.gz", "rt", encoding="utf-8") as raw_file:
        assert "upstream timed out" in raw_file.read()


def test_template_collector_executes_commands_and_builds_nginx_incident(tmp_path) -> None:
    executed: list[str] = []

    def fake_executor(asset_id: str, command: str, timeout: int) -> CommandOutput:
        executed.append(command)
        if "error.log" in command:
            return CommandOutput(stdout="2026/07/02 upstream timed out while connecting to upstream\n", stderr="", exit_code=0)
        if "access.log" in command:
            return CommandOutput(stdout='10.0.0.1 - - "GET /api" 502\n', stderr="", exit_code=0)
        return CommandOutput(stdout="active\nnginx: configuration file test is successful\n", stderr="", exit_code=0)

    store = FileRawLogStore(root=tmp_path)
    collector = StaticTemplateCollector(raw_log_store=store, executor=fake_executor)

    result = collector.run_template(
        collection_run_id="run_002",
        asset_id="nginx-01",
        asset_type="nginx",
        template=NGINX_BASIC_COLLECT,
    )

    assert len(executed) == 3
    assert result.status == "success"
    assert {event.source_type for event in result.events} >= {"nginx_error_log", "nginx_access_5xx", "nginx_status"}
    assert all(event.timestamp.tzinfo is timezone.utc for event in result.events)

    incidents: list[Incident] = build_incidents_from_log_events(result.events)
    assert {incident.rule_id for incident in incidents} >= {"nginx_5xx_detected", "nginx_upstream_timeout"}

