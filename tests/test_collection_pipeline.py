from __future__ import annotations

import gzip
from datetime import timezone

from sqlalchemy import select

from aiops_common.rules import Incident
from center.backend.app.db.session import create_sqlite_memory_session_factory, initialize_database
from center.backend.app.models import Asset, CollectionJob
from center.backend.app.models import CollectionRun as CollectionRunModel
from center.backend.app.models import Incident as IncidentModel
from center.backend.app.models import LogEvent as LogEventModel
from center.backend.app.collector.runner import CommandOutput, FileRawLogStore, StaticTemplateCollector
from center.backend.app.collector.templates import NGINX_BASIC_COLLECT, default_collection_templates
from center.backend.app.services.collection_execution import execute_collection_job
from center.backend.app.services.collection_results import persist_collection_result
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


def test_template_collector_executes_commands_and_builds_caddy_incidents(tmp_path) -> None:
    executed: list[str] = []
    caddy_templates = [template for template in default_collection_templates() if template["id"] == "caddy_basic_collect"]
    assert len(caddy_templates) == 1

    def fake_executor(asset_id: str, command: str, timeout: int) -> CommandOutput:
        executed.append(command)
        if "journalctl" in command:
            return CommandOutput(stdout="tls: failed to obtain certificate: acme error\n", stderr="", exit_code=0)
        if "access.log" in command:
            return CommandOutput(stdout='{"request":{"uri":"/api"},"status":502}\n', stderr="", exit_code=0)
        if "error.log" in command:
            return CommandOutput(stdout="reverse_proxy: dial tcp 10.0.0.8:8080: connect: connection refused\n", stderr="", exit_code=0)
        return CommandOutput(stdout="active\nValid configuration\n", stderr="", exit_code=0)

    store = FileRawLogStore(root=tmp_path)
    collector = StaticTemplateCollector(raw_log_store=store, executor=fake_executor)

    result = collector.run_template(
        collection_run_id="run_caddy_001",
        asset_id="caddy-01",
        asset_type="caddy",
        template=caddy_templates[0],
    )

    assert len(executed) == 4
    assert result.status == "success"
    assert {event.source_type for event in result.events} >= {
        "caddy_journal",
        "caddy_access_5xx",
        "caddy_error_log",
        "caddy_status",
    }
    with gzip.open(tmp_path / "run_caddy_001" / "caddy_access_5xx.gz", "rt", encoding="utf-8") as raw_file:
        assert '"status":502' in raw_file.read()

    incidents: list[Incident] = build_incidents_from_log_events(result.events)
    assert {incident.rule_id for incident in incidents} >= {
        "caddy_5xx_detected",
        "caddy_upstream_error",
        "caddy_tls_certificate_error",
    }


def test_persist_collection_result_indexes_logs_and_generates_incidents(tmp_path) -> None:
    def fake_executor(asset_id: str, command: str, timeout: int) -> CommandOutput:
        if "error.log" in command:
            return CommandOutput(stdout="2026/07/02 upstream timed out while connecting to upstream\n", stderr="", exit_code=0)
        if "access.log" in command:
            return CommandOutput(stdout='10.0.0.1 - - "GET /api" 502\n', stderr="", exit_code=0)
        return CommandOutput(stdout="active\nnginx: configuration file test is successful\n", stderr="", exit_code=0)

    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    collector = StaticTemplateCollector(raw_log_store=FileRawLogStore(root=tmp_path), executor=fake_executor)
    result = collector.run_template(
        collection_run_id="run_db_001",
        asset_id="nginx-db-01",
        asset_type="nginx",
        template=NGINX_BASIC_COLLECT,
    )

    with session_factory() as session:
        incidents = persist_collection_result(session, job_id="job_db_001", result=result)

        assert {incident.incident_id for incident in incidents} >= {
            "inc_nginx_5xx_detected_nginx-db-01",
            "inc_nginx_upstream_timeout_nginx-db-01",
        }
        assert session.get(CollectionRunModel, "run_db_001").status == "success"
        assert session.get(CollectionRunModel, "run_db_001").ended_at is not None
        assert set(session.scalars(select(LogEventModel.source_type))) >= {
            "nginx_error_log",
            "nginx_access_5xx",
            "nginx_status",
        }
        timeout_incident = session.get(IncidentModel, "inc_nginx_upstream_timeout_nginx-db-01")
        assert timeout_incident.evidence["collection_run_id"] == "run_db_001"
        assert timeout_incident.evidence["event_ids"]


def test_execute_collection_job_uses_database_assets_and_persists_mock_ssh_results(tmp_path) -> None:
    executed: list[tuple[str, str]] = []

    def fake_executor(asset_id: str, command: str, timeout: int) -> CommandOutput:
        executed.append((asset_id, command))
        if "error.log" in command:
            return CommandOutput(stdout="2026/07/02 upstream timed out while connecting to upstream\n", stderr="", exit_code=0)
        if "access.log" in command:
            return CommandOutput(stdout='10.0.0.1 - - "GET /api" 502\n', stderr="", exit_code=0)
        return CommandOutput(stdout="active\nnginx: configuration file test is successful\n", stderr="", exit_code=0)

    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with session_factory() as session:
        session.add(
            Asset(
                asset_id="asset_exec_nginx",
                hostname="nginx-exec-01",
                ip="10.0.0.50",
                asset_type="nginx",
                os_type="linux",
            )
        )
        session.add(
            Asset(
                asset_id="asset_exec_nginx_2",
                hostname="nginx-exec-02",
                ip="10.0.0.51",
                asset_type="nginx",
                os_type="linux",
            )
        )
        session.add(
            CollectionJob(
                job_id="job_exec_nginx",
                name="execute nginx mock",
                asset_ids=["asset_exec_nginx", "asset_exec_nginx_2"],
                template_id="nginx_basic_collect",
                schedule="manual",
            )
        )
        session.commit()

        results = execute_collection_job(
            session,
            job_id="job_exec_nginx",
            raw_log_store=FileRawLogStore(root=tmp_path),
            executor=fake_executor,
        )

        assert len(results) == 2
        assert [result.collection_run_id for result in results] == ["run_000001", "run_000002"]
        assert {result.status for result in results} == {"success"}
        assert len(executed) == 6
        assert list(session.scalars(select(CollectionRunModel.run_id).where(CollectionRunModel.job_id == "job_exec_nginx"))) == [
            "run_000001",
            "run_000002",
        ]
        assert session.scalar(select(LogEventModel.event_id).where(LogEventModel.source_type == "nginx_error_log")) is not None
        assert session.get(IncidentModel, "inc_nginx_upstream_timeout_asset_exec_nginx") is not None
