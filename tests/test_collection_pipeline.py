from __future__ import annotations

import gzip
import logging
import os
import re
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from inspect import signature
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from aiops_common.rules import Incident
from aiops_common.crypto import sha256_hex
from center.backend.app.db.session import create_sqlite_memory_session_factory, initialize_database
from center.backend.app.models import (
    Asset,
    CollectionJob,
    EmailOutboxDelivery,
    IMChannel,
    NotificationOutboxDelivery,
    NotificationOutboxEvent,
    SystemAuditLog,
)
from center.backend.app.models import CollectionRun as CollectionRunModel
from center.backend.app.models import Incident as IncidentModel
from center.backend.app.models import LogEvent as LogEventModel
from center.backend.app.collector.runner import CollectionResult, CommandOutput, FileRawLogStore, StaticTemplateCollector, _safe_path_segment
from center.backend.app.collector.templates import CADDY_BASIC_COLLECT, LINUX_BASIC_COLLECT, NGINX_BASIC_COLLECT, default_collection_templates
from center.backend.app.services.collection_execution import execute_collection_job
from center.backend.app.services.collection_results import persist_collection_result
from center.backend.app.services.im_channels import seal_webhook_url
from center.backend.app.services.incidents import build_incidents_from_log_events
from center.backend.app.services.notification_outbox import publish_notification_deliveries
from center.backend.app.services.smtp_notifications import SMTPNotificationRepository
from center.backend.app.ssh.executor import AsyncSSHRemoteRunner, DatabaseSSHCommandExecutor
from center.backend.app.worker import collection as collection_worker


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
    assert all(len(event.event_id or "") <= 64 for event in events)

    raw_path = Path(events[0].raw_block_path)
    relative_parts = raw_path.relative_to(tmp_path).parts
    assert len(relative_parts) == 3
    assert re.fullmatch(r"run_001-[0-9a-f]{12}", relative_parts[0])
    assert re.fullmatch(r"nginx-01-[0-9a-f]{12}", relative_parts[1])
    assert re.fullmatch(r"nginx_error_log-[0-9a-f]{12}\.gz", relative_parts[2])
    with gzip.open(raw_path, "rt", encoding="utf-8") as raw_file:
        assert "upstream timed out" in raw_file.read()


def test_linux_log_collection_does_not_fail_without_legacy_log_files() -> None:
    log_commands = [
        str(item["command"])
        for item in LINUX_BASIC_COLLECT["commands"]
        if item["id"] in {"collect_syslog", "collect_auth_log"}
    ]

    for command in log_commands:
        no_legacy_logs = (
            command.replace("/var/log/syslog", "/tmp/smartops-missing-syslog")
            .replace("/var/log/messages", "/tmp/smartops-missing-messages")
            .replace("/var/log/auth.log", "/tmp/smartops-missing-auth")
            .replace("/var/log/secure", "/tmp/smartops-missing-secure")
        )
        result = subprocess.run(
            ["/bin/sh", "-c", no_legacy_logs],
            env={"PATH": ""},
            check=False,
            capture_output=True,
            text=True,
        )

        assert result.returncode == 0
        assert "SMARTOPS_NO_LOG_SOURCE" in result.stdout


def test_file_raw_log_store_uses_stable_collision_free_sanitized_paths(tmp_path) -> None:
    store = FileRawLogStore(root=tmp_path)

    first = store.write_command_output(
        collection_run_id="run/path",
        asset_id="asset/a",
        asset_type="nginx",
        source_type="nginx/status",
        stdout="active\n",
        stderr="",
    )
    second = store.write_command_output(
        collection_run_id="run?path",
        asset_id="asset?a",
        asset_type="nginx",
        source_type="nginx?status",
        stdout="inactive\n",
        stderr="",
    )
    repeated = store.write_command_output(
        collection_run_id="run/path",
        asset_id="asset/a",
        asset_type="nginx",
        source_type="nginx/status",
        stdout="active\n",
        stderr="",
    )

    assert first[0].raw_block_path != second[0].raw_block_path
    assert first[0].raw_block_path == repeated[0].raw_block_path
    assert "asset_a-" in first[0].raw_block_path
    assert "asset_a-" in second[0].raw_block_path


def test_file_raw_log_store_clean_segment_cannot_collide_with_unsafe_encoding(tmp_path) -> None:
    store = FileRawLogStore(root=tmp_path)
    unsafe_asset_id = "asset/a"
    old_unsafe_encoding = f"asset_a-{sha256_hex(unsafe_asset_id)[:12]}"

    unsafe = store.write_command_output(
        collection_run_id="run-clean-collision",
        asset_id=unsafe_asset_id,
        asset_type="nginx",
        source_type="status",
        stdout="unsafe\n",
        stderr="",
    )
    clean = store.write_command_output(
        collection_run_id="run-clean-collision",
        asset_id=old_unsafe_encoding,
        asset_type="nginx",
        source_type="status",
        stdout="clean\n",
        stderr="",
    )

    assert unsafe[0].raw_block_path != clean[0].raw_block_path
    with gzip.open(unsafe[0].raw_block_path, "rt", encoding="utf-8") as raw_file:
        assert raw_file.read() == "unsafe\n"
    with gzip.open(clean[0].raw_block_path, "rt", encoding="utf-8") as raw_file:
        assert raw_file.read() == "clean\n"


def test_raw_log_cleanup_deletes_only_expired_gzip_and_empty_directories_without_following_symlinks(tmp_path) -> None:
    root = tmp_path / "raw"
    outside = tmp_path / "outside"
    expired_at = datetime(2026, 6, 1, tzinfo=timezone.utc)
    now = datetime(2026, 7, 16, tzinfo=timezone.utc)
    expired_file = root / "old-run" / "asset" / "expired.gz"
    fresh_file = root / "fresh-run" / "asset" / "fresh.gz"
    outside_file = outside / "outside.gz"
    expired_file.parent.mkdir(parents=True)
    fresh_file.parent.mkdir(parents=True)
    outside.mkdir()
    expired_file.write_bytes(b"old")
    fresh_file.write_bytes(b"fresh")
    outside_file.write_bytes(b"outside")
    os.utime(expired_file, (expired_at.timestamp(), expired_at.timestamp()))
    os.utime(outside_file, (expired_at.timestamp(), expired_at.timestamp()))
    (root / "linked-file.gz").symlink_to(outside_file)
    (root / "linked-dir").symlink_to(outside, target_is_directory=True)

    result = FileRawLogStore(root).cleanup_expired(retention_days=30, now=now)

    assert result.deleted_files == 1
    assert result.deleted_directories == 2
    assert not expired_file.exists()
    assert fresh_file.exists()
    assert outside_file.exists()
    assert (root / "linked-file.gz").is_symlink()
    assert (root / "linked-dir").is_symlink()


@pytest.mark.parametrize("configured_value", ["invalid", "0", "-7"])
def test_worker_raw_log_cleanup_uses_default_retention_and_throttles_by_root(
    tmp_path,
    monkeypatch,
    configured_value,
) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    root = tmp_path / configured_value
    store = FileRawLogStore(root)
    now = datetime(2026, 7, 16, tzinfo=timezone.utc)
    first_expired = root / "first" / "expired.gz"
    first_expired.parent.mkdir(parents=True)
    first_expired.write_bytes(b"old")
    expired_at = now - timedelta(days=31)
    os.utime(first_expired, (expired_at.timestamp(), expired_at.timestamp()))
    monkeypatch.setenv("SMARTOPS_RAW_LOG_RETENTION_DAYS", configured_value)

    with session_factory() as session:
        collection_worker.cleanup_raw_logs_if_due(
            session,
            store,
            now=now,
            monotonic_seconds=100.0,
        )
        assert not first_expired.exists()

        second_expired = root / "second" / "expired.gz"
        second_expired.parent.mkdir(parents=True)
        second_expired.write_bytes(b"old")
        os.utime(second_expired, (expired_at.timestamp(), expired_at.timestamp()))
        collection_worker.cleanup_raw_logs_if_due(
            session,
            store,
            now=now,
            monotonic_seconds=101.0,
        )
        assert second_expired.exists()

        collection_worker.cleanup_raw_logs_if_due(
            session,
            store,
            now=now,
            monotonic_seconds=3_701.0,
        )
        assert not second_expired.exists()


def test_worker_raw_log_cleanup_failure_is_safely_audited_and_does_not_block_run(tmp_path, monkeypatch) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    secret_root = tmp_path / "raw-secret-token"
    outside = tmp_path / "outside"
    outside.mkdir()
    secret_root.symlink_to(outside, target_is_directory=True)
    monkeypatch.setenv("SMARTOPS_RAW_LOG_RETENTION_DAYS", "30")

    with session_factory() as session:
        response = collection_worker.run_collection_job_worker(
            session=session,
            run_id="missing-run",
            raw_log_store=FileRawLogStore(secret_root),
            executor=lambda *_args: CommandOutput(stdout="", stderr="", exit_code=0),
        )

        assert response == {"run_id": "missing-run", "status": "ignored"}
        audit = session.scalar(select(SystemAuditLog).where(SystemAuditLog.event_type == "raw_log_cleanup_failed"))
        assert audit is not None
        assert audit.payload == {
            "error_type": "ValueError",
            "retention_days": 30,
            "root_hash": sha256_hex(str(secret_root.absolute())),
        }
        assert "raw-secret-token" not in str(audit.payload)


def test_template_collector_executes_commands_and_builds_nginx_incident(tmp_path) -> None:
    executed: list[str] = []

    def fake_executor(asset_id: str, command: str, timeout: int) -> CommandOutput:
        executed.append(command)
        if "error.log" in command:
            return CommandOutput(stdout="2026/07/02 upstream timed out while connecting to upstream\n", stderr="", exit_code=0)
        if "access.log" in command:
            return CommandOutput(stdout='10.0.0.1 - - "GET /api" 502\n', stderr="", exit_code=0)
        return CommandOutput(stdout="active\nSMARTOPS_EXIT_CODE=0\n", stderr="", exit_code=0)

    store = FileRawLogStore(root=tmp_path)
    collector = StaticTemplateCollector(raw_log_store=store, executor=fake_executor)

    result = collector.run_template(
        collection_run_id="run_002",
        asset_id="nginx-01",
        asset_type="nginx",
        template=NGINX_BASIC_COLLECT,
    )

    assert len(executed) == 4
    assert result.status == "success"
    assert {event.source_type for event in result.events} >= {
        "nginx_error_log",
        "nginx_access_5xx",
        "nginx_service_status",
        "nginx_config_status",
    }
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
        return CommandOutput(stdout="active\nSMARTOPS_EXIT_CODE=0\n", stderr="", exit_code=0)

    store = FileRawLogStore(root=tmp_path)
    collector = StaticTemplateCollector(raw_log_store=store, executor=fake_executor)

    result = collector.run_template(
        collection_run_id="run_caddy_001",
        asset_id="caddy-01",
        asset_type="caddy",
        template=caddy_templates[0],
    )

    assert len(executed) == 5
    assert result.status == "success"
    assert {event.source_type for event in result.events} >= {
        "caddy_journal",
        "caddy_access_5xx",
        "caddy_error_log",
        "caddy_service_status",
        "caddy_config_status",
    }
    caddy_access_path = (
        tmp_path
        / _safe_path_segment("run_caddy_001")
        / _safe_path_segment("caddy-01")
        / f'{_safe_path_segment("caddy_access_5xx")}.gz'
    )
    with gzip.open(caddy_access_path, "rt", encoding="utf-8") as raw_file:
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
            "nginx_service_status",
            "nginx_config_status",
        }
        timeout_incident = session.get(IncidentModel, "inc_nginx_upstream_timeout_nginx-db-01")
        assert timeout_incident.evidence["collection_run_id"] == "run_db_001"
        assert timeout_incident.evidence["event_ids"]


def test_persist_collection_result_does_not_finish_an_existing_running_parent(tmp_path) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    collector = StaticTemplateCollector(
        raw_log_store=FileRawLogStore(root=tmp_path),
        executor=lambda asset_id, command, timeout: CommandOutput(stdout="healthy\n", stderr="", exit_code=0),
    )
    result = collector.run_template(
        collection_run_id="run_parent_running",
        asset_id="asset_parent_running",
        asset_type="nginx",
        template=NGINX_BASIC_COLLECT,
    )

    with session_factory() as session:
        session.add_all(
            [
                Asset(
                    asset_id="asset_parent_running",
                    hostname="parent-running",
                    ip="10.0.0.76",
                    asset_type="nginx",
                    os_type="linux",
                ),
                CollectionRunModel(
                    run_id="run_parent_running",
                    job_id="job_parent_running",
                    status="running",
                    trigger_source="manual",
                ),
            ]
        )
        session.commit()

        persist_collection_result(session, job_id="job_parent_running", result=result)

        stored_run = session.get(CollectionRunModel, "run_parent_running")
        assert stored_run is not None
        assert stored_run.status == "running"
        assert stored_run.ended_at is None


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
        assert len(executed) == 2 * len(NGINX_BASIC_COLLECT["commands"])
        assert list(session.scalars(select(CollectionRunModel.run_id).where(CollectionRunModel.job_id == "job_exec_nginx"))) == [
            "run_000001",
            "run_000002",
        ]
        assert session.scalar(select(LogEventModel.event_id).where(LogEventModel.source_type == "nginx_error_log")) is not None
        assert session.get(IncidentModel, "inc_nginx_upstream_timeout_asset_exec_nginx") is not None


def test_collection_run_worker_claims_once_and_uses_one_run_for_multiple_assets(tmp_path) -> None:
    executed: list[tuple[str, str]] = []
    heartbeats: list[tuple[str, str]] = []

    def fake_executor(asset_id: str, command: str, timeout: int) -> CommandOutput:
        executed.append((asset_id, command))
        return CommandOutput(stdout=f"ok {asset_id}\n", stderr="", exit_code=0)

    def heartbeat(run_id: str, lease_token: str) -> bool:
        heartbeats.append((run_id, lease_token))
        return True

    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with session_factory() as session:
        session.add_all(
            [
                Asset(asset_id="asset_worker_1", hostname="worker-1", ip="10.0.0.71", asset_type="nginx", os_type="linux"),
                Asset(asset_id="asset_worker_2", hostname="worker-2", ip="10.0.0.72", asset_type="nginx", os_type="linux"),
                CollectionJob(
                    job_id="job_worker_once",
                    name="durable worker",
                    asset_ids=["asset_worker_1", "asset_worker_2"],
                    template_id="nginx_basic_collect",
                    schedule="manual",
                ),
                CollectionRunModel(run_id="run_worker_once", job_id="job_worker_once", status="queued", trigger_source="manual"),
            ]
        )
        session.commit()

        first = collection_worker.run_collection_job_worker(
            session=session,
            run_id="run_worker_once",
            raw_log_store=FileRawLogStore(root=tmp_path),
            executor=fake_executor,
            heartbeat=heartbeat,
        )
        duplicate = collection_worker.run_collection_job_worker(
            session=session,
            run_id="run_worker_once",
            raw_log_store=FileRawLogStore(root=tmp_path),
            executor=fake_executor,
        )

        assert first["status"] == "success"
        assert {item["run_id"] for item in first["runs"]} == {"run_worker_once"}
        assert duplicate == {"run_id": "run_worker_once", "status": "ignored"}
        assert len(executed) == 2 * len(NGINX_BASIC_COLLECT["commands"])
        assert len(heartbeats) == 2
        assert {run_id for run_id, _lease_token in heartbeats} == {"run_worker_once"}
        assert len({lease_token for _run_id, lease_token in heartbeats}) == 1

        stored_run = session.get(CollectionRunModel, "run_worker_once")
        assert stored_run is not None
        assert stored_run.status == "success"
        assert (stored_run.total_assets, stored_run.success_assets, stored_run.failed_assets) == (2, 2, 0)
        assert stored_run.error_summary is None
        assert stored_run.lease_token is None

        stored_events = list(session.scalars(select(LogEventModel).order_by(LogEventModel.asset_id, LogEventModel.source_type)))
        assert {event.asset_id for event in stored_events} == {"asset_worker_1", "asset_worker_2"}
        expected_paths = {
            str(
                tmp_path
                / _safe_path_segment("run_worker_once")
                / _safe_path_segment(event.asset_id)
                / f"{_safe_path_segment(event.source_type)}.gz"
            )
            for event in stored_events
        }
        assert {str(event.raw_block_path) for event in stored_events} == expected_paths
        assert all(Path(raw_path).is_file() for raw_path in expected_paths)


def test_collection_worker_keeps_successful_run_when_one_outbox_publish_fails(tmp_path) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    secret_error = "redis://worker:never-log@redis"
    published: list[str] = []
    with session_factory() as session:
        session.add_all(
            [
                Asset(asset_id="asset_fanout", hostname="fanout", ip="10.0.0.87", asset_type="nginx", os_type="linux"),
                CollectionJob(
                    job_id="job_fanout",
                    name="fanout",
                    asset_ids=["asset_fanout"],
                    template_id="nginx_basic_collect",
                    schedule="manual",
                ),
                CollectionRunModel(run_id="run_fanout", job_id="job_fanout", status="queued", trigger_source="manual"),
                IMChannel(channel_id="channel_a", channel_type="feishu", webhook_url_encrypted="sealed", enabled=True),
                IMChannel(channel_id="channel_b", channel_type="wecom", webhook_url_encrypted="sealed", enabled=True),
            ]
        )
        session.commit()

        def publish(delivery_id: str) -> None:
            published.append(delivery_id)
            if len(published) == 1:
                raise RuntimeError(secret_error)

        response = collection_worker.run_collection_job_worker(
            session=session,
            run_id="run_fanout",
            raw_log_store=FileRawLogStore(tmp_path),
            executor=lambda _asset, command, _timeout: (
                CommandOutput(stdout='10.0.0.1 - - "GET /api" 502\n', stderr="", exit_code=0)
                if "access.log" in command
                else CommandOutput(stdout="healthy\nSMARTOPS_EXIT_CODE=0\n", stderr="", exit_code=0)
            ),
            notification_publisher=publish,
        )

        assert response["status"] == "success"
        assert session.get(CollectionRunModel, "run_fanout").status == "success"
        deliveries = list(session.scalars(select(NotificationOutboxDelivery).order_by(NotificationOutboxDelivery.delivery_id)))
        assert len(deliveries) == 2
        assert [delivery.status for delivery in deliveries] == ["pending", "queued"]
        audit = session.scalar(
            select(SystemAuditLog).where(SystemAuditLog.event_type == "incident_notification_enqueue_failed")
        )
        assert audit is not None
        assert audit.payload["error_type"] == "RuntimeError"
        assert secret_error not in str(audit.payload)


def test_collection_run_worker_counts_failed_assets_and_summarizes_each_failure(tmp_path) -> None:
    def fake_executor(asset_id: str, command: str, timeout: int) -> CommandOutput:
        if asset_id == "asset_worker_failed":
            return CommandOutput(stdout="", stderr="SSH authentication failed", exit_code=255)
        return CommandOutput(stdout="healthy\n", stderr="", exit_code=0)

    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with session_factory() as session:
        session.add_all(
            [
                Asset(asset_id="asset_worker_ok", hostname="worker-ok", ip="10.0.0.73", asset_type="nginx", os_type="linux"),
                Asset(
                    asset_id="asset_worker_failed",
                    hostname="worker-failed",
                    ip="10.0.0.74",
                    asset_type="nginx",
                    os_type="linux",
                ),
                CollectionJob(
                    job_id="job_worker_partial",
                    name="partial durable worker",
                    asset_ids=["asset_worker_ok", "asset_worker_failed"],
                    template_id="nginx_basic_collect",
                    schedule="manual",
                ),
                CollectionRunModel(run_id="run_worker_partial", job_id="job_worker_partial", status="queued", trigger_source="schedule"),
            ]
        )
        session.commit()

        response = collection_worker.run_collection_job_worker(
            session=session,
            run_id="run_worker_partial",
            raw_log_store=FileRawLogStore(root=tmp_path),
            executor=fake_executor,
        )

        assert response["status"] == "partial_failure"
        assert {item["asset_id"]: item["status"] for item in response["runs"]} == {
            "asset_worker_ok": "success",
            "asset_worker_failed": "failed",
        }
        stored_run = session.get(CollectionRunModel, "run_worker_partial")
        assert stored_run is not None
        assert (stored_run.total_assets, stored_run.success_assets, stored_run.failed_assets) == (2, 1, 1)
        expected_command_count = len(NGINX_BASIC_COLLECT["commands"])
        assert stored_run.error_summary == f"asset_worker_failed: {expected_command_count}/{expected_command_count} commands failed"


def test_collection_run_aggregate_keeps_single_partially_collected_asset_partial() -> None:
    result = CollectionResult(
        collection_run_id="run_single_partial",
        asset_id="asset_single_partial",
        status="partial_failure",
        events=[],
        command_count=3,
        failed_command_count=2,
        error_summary="2/3 commands failed",
    )

    assert collection_worker._aggregate_status([result]) == "partial_failure"


def test_collection_run_worker_commits_failed_terminal_state_after_unexpected_exception(tmp_path) -> None:
    def exploding_executor(asset_id: str, command: str, timeout: int) -> CommandOutput:
        raise RuntimeError("unexpected executor failure")

    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with session_factory() as session:
        session.add_all(
            [
                Asset(asset_id="asset_worker_broken", hostname="worker-broken", ip="10.0.0.75", asset_type="nginx", os_type="linux"),
                CollectionJob(
                    job_id="job_worker_broken",
                    name="broken durable worker",
                    asset_ids=["asset_worker_broken"],
                    template_id="nginx_basic_collect",
                    schedule="manual",
                ),
                CollectionRunModel(run_id="run_worker_broken", job_id="job_worker_broken", status="queued", trigger_source="manual"),
            ]
        )
        session.commit()

        with pytest.raises(RuntimeError, match="unexpected executor failure"):
            collection_worker.run_collection_job_worker(
                session=session,
                run_id="run_worker_broken",
                raw_log_store=FileRawLogStore(root=tmp_path),
                executor=exploding_executor,
            )

        session.expire_all()
        stored_run = session.get(CollectionRunModel, "run_worker_broken")
        assert stored_run is not None
        assert stored_run.status == "failed"
        assert (stored_run.total_assets, stored_run.success_assets, stored_run.failed_assets) == (1, 0, 1)
        assert stored_run.ended_at is not None
        assert stored_run.error_summary == "RuntimeError: unexpected executor failure"


def test_collection_run_worker_rolls_back_all_asset_results_when_later_asset_raises(tmp_path) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with session_factory() as session:
        session.add_all(
            [
                Asset(asset_id="asset_first", hostname="first", ip="10.0.0.83", asset_type="nginx", os_type="linux"),
                Asset(asset_id="asset_second", hostname="second", ip="10.0.0.84", asset_type="nginx", os_type="linux"),
                CollectionJob(
                    job_id="job_atomic_assets",
                    name="atomic assets",
                    asset_ids=["asset_first", "asset_second"],
                    template_id="nginx_basic_collect",
                    schedule="manual",
                ),
                CollectionRunModel(run_id="run_atomic_assets", job_id="job_atomic_assets", status="queued", trigger_source="manual"),
            ]
        )
        session.commit()

        def executor(asset_id: str, command: str, timeout: int) -> CommandOutput:
            if asset_id == "asset_second":
                raise RuntimeError("second asset failed unexpectedly")
            if "access.log" in command:
                return CommandOutput(stdout='10.0.0.1 - - "GET /api" 502\n', stderr="", exit_code=0)
            return CommandOutput(stdout="healthy\n", stderr="", exit_code=0)

        with pytest.raises(RuntimeError, match="second asset failed unexpectedly"):
            collection_worker.run_collection_job_worker(
                session=session,
                run_id="run_atomic_assets",
                raw_log_store=FileRawLogStore(root=tmp_path),
                executor=executor,
            )

        session.expire_all()
        stored_run = session.get(CollectionRunModel, "run_atomic_assets")
        assert stored_run is not None
        assert stored_run.status == "failed"
        assert (stored_run.total_assets, stored_run.success_assets, stored_run.failed_assets) == (2, 0, 2)
        assert list(session.scalars(select(LogEventModel))) == []
        assert list(session.scalars(select(IncidentModel))) == []


def test_collection_run_worker_rolls_back_failed_transaction_before_marking_run_failed(tmp_path, monkeypatch) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with session_factory() as session:
        session.add_all(
            [
                Asset(asset_id="asset_worker_rollback", hostname="worker-rollback", ip="10.0.0.77", asset_type="nginx", os_type="linux"),
                CollectionJob(
                    job_id="job_worker_rollback",
                    name="rollback durable worker",
                    asset_ids=["asset_worker_rollback"],
                    template_id="nginx_basic_collect",
                    schedule="manual",
                ),
                CollectionRunModel(
                    run_id="run_worker_rollback",
                    job_id="job_worker_rollback",
                    status="queued",
                    trigger_source="manual",
                ),
            ]
        )
        session.commit()

        def fail_with_broken_transaction(session, run, raw_log_store, executor, heartbeat=None):
            session.expunge(run)
            session.add(
                CollectionRunModel(
                    run_id="run_worker_rollback",
                    job_id="job_worker_rollback",
                    status="running",
                    trigger_source="manual",
                )
            )
            session.flush()

        monkeypatch.setattr(collection_worker, "execute_claimed_collection_run", fail_with_broken_transaction)

        with pytest.raises(IntegrityError):
            collection_worker.run_collection_job_worker(
                session=session,
                run_id="run_worker_rollback",
                raw_log_store=FileRawLogStore(root=tmp_path),
                executor=lambda asset_id, command, timeout: CommandOutput(stdout="", stderr="", exit_code=0),
            )

        session.expire_all()
        stored_run = session.get(CollectionRunModel, "run_worker_rollback")
        assert stored_run is not None
        assert stored_run.status == "failed"
        assert stored_run.ended_at is not None
        assert stored_run.error_summary is not None
        assert stored_run.error_summary.startswith("IntegrityError:")


def test_collection_message_accepts_only_run_id_and_builds_real_database_executor() -> None:
    assert hasattr(collection_worker, "execute_collection_run_message")
    assert list(signature(collection_worker.execute_collection_run_message).parameters) == ["run_id"]

    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with session_factory() as session:
        executor = collection_worker.get_collection_executor(session)

        assert isinstance(executor, DatabaseSSHCommandExecutor)
        assert executor.session is session
        assert isinstance(executor.runner, AsyncSSHRemoteRunner)


def test_production_collection_message_factory_passes_real_database_ssh_executor(monkeypatch, tmp_path) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    observed: list[object] = []

    def recording_worker(*, session, run_id, raw_log_store, executor, heartbeat):
        observed.extend([session, run_id, raw_log_store, executor, heartbeat])
        return {"run_id": run_id, "status": "ignored"}

    monkeypatch.setattr(collection_worker, "SessionLocal", session_factory)
    monkeypatch.setattr(collection_worker, "get_raw_log_store", lambda: FileRawLogStore(tmp_path))
    monkeypatch.setattr(collection_worker, "run_collection_job_worker", recording_worker)

    response = collection_worker.execute_collection_run_message("run_factory_real")

    assert response == {"run_id": "run_factory_real", "status": "ignored"}
    assert observed[1] == "run_factory_real"
    assert isinstance(observed[2], FileRawLogStore)
    assert isinstance(observed[3], DatabaseSSHCommandExecutor)
    assert observed[4] is collection_worker._heartbeat_collection_run
    assert observed[3].session is observed[0]
    assert isinstance(observed[3].runner, AsyncSSHRemoteRunner)


def test_concurrent_collection_claims_execute_commands_once_with_two_sessions(tmp_path) -> None:
    database_path = tmp_path / "concurrent-claim.db"
    engine = create_engine(f"sqlite+pysqlite:///{database_path}", future=True)
    session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)
    initialize_database(engine)
    with session_factory() as session:
        session.add_all(
            [
                Asset(asset_id="asset_concurrent", hostname="concurrent", ip="10.0.0.85", asset_type="nginx", os_type="linux"),
                CollectionJob(
                    job_id="job_concurrent",
                    name="concurrent claim",
                    asset_ids=["asset_concurrent"],
                    template_id="nginx_basic_collect",
                    schedule="manual",
                ),
                CollectionRunModel(run_id="run_concurrent", job_id="job_concurrent", status="queued", trigger_source="manual"),
            ]
        )
        session.commit()

    barrier = threading.Barrier(2)
    executed: list[str] = []
    executed_lock = threading.Lock()

    def executor(asset_id: str, command: str, timeout: int) -> CommandOutput:
        with executed_lock:
            executed.append(command)
        return CommandOutput(stdout="healthy\n", stderr="", exit_code=0)

    def deliver() -> dict[str, object]:
        with session_factory() as session:
            barrier.wait()
            return collection_worker.run_collection_job_worker(
                session=session,
                run_id="run_concurrent",
                raw_log_store=FileRawLogStore(tmp_path / "raw"),
                executor=executor,
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = [future.result() for future in [pool.submit(deliver), pool.submit(deliver)]]

    assert sorted(response["status"] for response in responses) == ["ignored", "success"]
    assert len(executed) == len(NGINX_BASIC_COLLECT["commands"])


def test_collection_worker_configures_redis_broker_from_redis_url_without_logging_secret(monkeypatch, caplog) -> None:
    configured: list[object] = []

    class RecordingDramatiq:
        @staticmethod
        def set_broker(broker: object) -> None:
            configured.append(broker)

    class RecordingRedisBroker:
        def __init__(self, *, url: str) -> None:
            self.url = url

    redis_url = "redis://worker:broker-secret@redis:6379/4"
    monkeypatch.setenv("REDIS_URL", redis_url)

    broker = collection_worker.configure_collection_broker(
        dramatiq_module=RecordingDramatiq,
        redis_broker_type=RecordingRedisBroker,
    )

    assert isinstance(broker, RecordingRedisBroker)
    assert broker.url == redis_url
    assert configured == [broker]
    assert "broker-secret" not in caplog.text


@pytest.mark.parametrize(
    ("template", "service_source", "config_source"),
    [
        (NGINX_BASIC_COLLECT, "nginx_service_status", "nginx_config_status"),
        (CADDY_BASIC_COLLECT, "caddy_service_status", "caddy_config_status"),
    ],
)
def test_service_and_config_health_checks_are_independent_commands(template, service_source, config_source) -> None:
    commands = {command["source_type"]: command for command in template["commands"]}

    assert service_source in commands
    assert config_source in commands
    assert commands[service_source]["id"] != commands[config_source]["id"]
    assert "systemctl is-active" in commands[service_source]["command"]
    assert "SMARTOPS_EXIT_CODE" in commands[service_source]["command"]
    assert "validate" in commands[config_source]["command"] or " -t" in commands[config_source]["command"]
    assert "SMARTOPS_EXIT_CODE" in commands[config_source]["command"]


def test_inactive_service_is_not_hidden_by_successful_configuration_check(tmp_path) -> None:
    def fake_executor(asset_id: str, command: str, timeout: int) -> CommandOutput:
        if "systemctl is-active nginx" in command:
            return CommandOutput(stdout="inactive\nSMARTOPS_EXIT_CODE=3\n", stderr="", exit_code=3)
        if "nginx -t" in command:
            return CommandOutput(stdout="nginx: configuration file test is successful\nSMARTOPS_EXIT_CODE=0\n", stderr="", exit_code=0)
        return CommandOutput(stdout="", stderr="", exit_code=0)

    result = StaticTemplateCollector(FileRawLogStore(tmp_path), fake_executor).run_template(
        collection_run_id="run_inactive_nginx",
        asset_id="nginx-inactive",
        asset_type="nginx",
        template=NGINX_BASIC_COLLECT,
    )

    assert result.status == "partial_failure"
    assert {incident.rule_id for incident in build_incidents_from_log_events(result.events)} == {"nginx_service_inactive"}


def test_persist_collection_result_commits_outbox_before_publishing_enabled_channel_deliveries(
    tmp_path,
    monkeypatch,
) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    published: list[str] = []
    monkeypatch.setenv("SMARTOPS_CENTER_ENCRYPTION_KEY", "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY")

    with session_factory() as session:
        session.add_all(
            [
                Asset(asset_id="asset_notify", hostname="notify", ip="10.0.0.81", asset_type="nginx", os_type="linux"),
                IMChannel(channel_id="enabled", channel_type="feishu", webhook_url_encrypted="sealed", enabled=True),
                IMChannel(channel_id="disabled", channel_type="wecom", webhook_url_encrypted="sealed", enabled=False),
            ]
        )
        session.commit()
        smtp = SMTPNotificationRepository(session)
        smtp.save_configuration(
            host="smtp.example.test",
            port=587,
            tls_mode="starttls",
            username=None,
            password=None,
            sender="ops@example.test",
            reply_to=None,
            enabled=True,
        )
        smtp.save_policies(
            {"运维组": ["ops@example.test"]},
            {"high_incident": ["运维组"]},
            {"high_incident": True},
        )
        committed = False
        original_commit = session.commit

        def recording_commit() -> None:
            nonlocal committed
            original_commit()
            committed = True

        monkeypatch.setattr(session, "commit", recording_commit)

        def publish(delivery_id: str) -> None:
            assert committed is True
            with session_factory() as committed_session:
                delivery = committed_session.get(NotificationOutboxDelivery, delivery_id)
                assert delivery is not None
                assert delivery.status == "pending"
            published.append(delivery_id)

        persist_collection_result(
            session,
            job_id="job_notify",
            result=_nginx_5xx_result("run_notify_new", "asset_notify", tmp_path),
            publish_notification=publish,
        )

        event = session.scalar(select(NotificationOutboxEvent))
        delivery = session.scalar(select(NotificationOutboxDelivery))
        assert event is not None
        assert event.incident_id == "inc_nginx_5xx_detected_asset_notify"
        assert event.source_run_id == "run_notify_new"
        assert event.event_kind == "new"
        assert event.severity == "high"
        assert delivery is not None
        assert delivery.event_id == event.event_id
        assert delivery.channel_id == "enabled"
        assert delivery.status == "queued"
        email_delivery = session.scalar(select(EmailOutboxDelivery))
        assert email_delivery is not None
        assert email_delivery.event_type == "high_incident"
        assert email_delivery.recipients == ["ops@example.test"]
        assert email_delivery.status == "pending"

    assert published == [delivery.delivery_id]


def test_collection_result_rollback_discards_incident_event_and_all_delivery_rows(tmp_path) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    with session_factory() as session:
        session.add_all(
            [
                Asset(asset_id="asset_rollback", hostname="rollback", ip="10.0.0.86", asset_type="nginx", os_type="linux"),
                IMChannel(channel_id="first", channel_type="feishu", webhook_url_encrypted="sealed", enabled=True),
                IMChannel(channel_id="second", channel_type="wecom", webhook_url_encrypted="sealed", enabled=True),
            ]
        )
        session.commit()

        persist_collection_result(
            session,
            job_id="job_notify",
            result=_nginx_5xx_result("run_notify_rollback", "asset_rollback", tmp_path),
            commit=False,
        )

        assert session.scalar(select(NotificationOutboxEvent)) is not None
        assert len(list(session.scalars(select(NotificationOutboxDelivery)))) == 2
        session.rollback()
        assert session.scalar(select(IncidentModel)) is None
        assert session.scalar(select(NotificationOutboxEvent)) is None
        assert session.scalar(select(NotificationOutboxDelivery)) is None


def test_persist_collection_result_notifies_only_on_creation_or_severity_upgrade(tmp_path) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    published: list[str] = []

    with session_factory() as session:
        session.add_all(
            [
                Asset(asset_id="asset_change", hostname="change", ip="10.0.0.82", asset_type="nginx", os_type="linux"),
                IMChannel(channel_id="enabled", channel_type="dingtalk", webhook_url_encrypted="sealed", enabled=True),
            ]
        )
        session.commit()
        publisher = published.append

        persist_collection_result(
            session,
            job_id="job_notify",
            result=_nginx_5xx_result("run_notify_first", "asset_change", tmp_path),
            publish_notification=publisher,
        )
        persist_collection_result(
            session,
            job_id="job_notify",
            result=_nginx_5xx_result("run_notify_unchanged", "asset_change", tmp_path),
            publish_notification=publisher,
        )

        incident = session.get(IncidentModel, "inc_nginx_5xx_detected_asset_change")
        assert incident is not None
        incident.severity = "medium"
        session.commit()

        persist_collection_result(
            session,
            job_id="job_notify",
            result=_nginx_5xx_result("run_notify_upgrade", "asset_change", tmp_path),
            publish_notification=publisher,
        )

        events = list(session.scalars(select(NotificationOutboxEvent).order_by(NotificationOutboxEvent.created_at)))
        deliveries = list(session.scalars(select(NotificationOutboxDelivery).order_by(NotificationOutboxDelivery.created_at)))

    assert [event.event_kind for event in events] == ["new", "severity_upgrade"]
    assert [event.source_run_id for event in events] == ["run_notify_first", "run_notify_upgrade"]
    assert len({event.event_id for event in events}) == 2
    assert len({delivery.delivery_id for delivery in deliveries}) == 2
    assert published == [delivery.delivery_id for delivery in deliveries]


def test_notification_actor_loads_database_records_and_uses_configured_webhook_adapter(monkeypatch) -> None:
    from center.backend.app.worker import notifications as notification_worker

    monkeypatch.setenv("SMARTOPS_CENTER_ENCRYPTION_KEY", "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY")
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    deliveries: list[dict[str, object]] = []
    delivery_id = "nod_real"

    with session_factory() as session:
        session.add_all(
            [
                CollectionRunModel(run_id="run_notify_actor", job_id="job_notify", status="success"),
                IMChannel(
                    channel_id="im_real",
                    channel_type="feishu",
                    webhook_url_encrypted=seal_webhook_url("https://im.example.test/hook/actor-secret"),
                    signing_secret_encrypted=seal_webhook_url("signing-secret"),
                    enabled=True,
                ),
                IncidentModel(
                    incident_id="inc_real",
                    title="Nginx service inactive",
                    severity="high",
                    status="open",
                    asset_ids=["nginx-01"],
                    evidence={"source_types": ["nginx_service_status"]},
                ),
                NotificationOutboxEvent(
                    event_id="noe_real",
                    incident_id="inc_real",
                    source_run_id="run_notify_actor",
                    event_kind="new",
                    severity="high",
                ),
                NotificationOutboxDelivery(
                    delivery_id=delivery_id,
                    event_id="noe_real",
                    channel_id="im_real",
                    status="pending",
                ),
            ]
        )
        session.commit()

    def recording_adapter(channel_type, webhook_url, message, signing_secret=None) -> None:
        deliveries.append(
            {
                "channel_type": channel_type,
                "webhook_url": webhook_url,
                "message": message,
                "signing_secret": signing_secret,
            }
        )

    response = notification_worker.send_incident_notification(
        delivery_id,
        session_factory=session_factory,
        adapter=recording_adapter,
    )

    assert response == {"delivery_id": delivery_id, "status": "delivered"}
    assert deliveries == [
        {
            "channel_type": "feishu",
            "webhook_url": "https://im.example.test/hook/actor-secret",
            "message": {
                "title": "SmartOps 事件告警：Nginx service inactive",
                "risk_level": "high",
                "approval_url": "/incidents/inc_real",
                "delivery_id": delivery_id,
            },
            "signing_secret": "signing-secret",
        }
    ]
    with session_factory() as session:
        stored_delivery = session.get(NotificationOutboxDelivery, delivery_id)
        assert stored_delivery is not None
        assert stored_delivery.status == "delivered"
        assert stored_delivery.attempts == 1
        assert stored_delivery.delivered_at is not None
        audit = session.scalar(select(SystemAuditLog).where(SystemAuditLog.event_type == "incident_notification_sent"))
        assert audit is not None
        assert audit.payload == {
            "delivery_id": delivery_id,
            "channel_id": "im_real",
            "channel_type": "feishu",
            "incident_id": "inc_real",
        }

    duplicate = notification_worker.send_incident_notification(
        delivery_id,
        session_factory=session_factory,
        adapter=recording_adapter,
    )
    assert duplicate == {"delivery_id": delivery_id, "status": "ignored"}
    assert len(deliveries) == 1


def test_notification_actor_records_safe_failure_and_has_finite_retries(monkeypatch, caplog) -> None:
    from center.backend.app.worker import notifications as notification_worker

    monkeypatch.setenv("SMARTOPS_CENTER_ENCRYPTION_KEY", "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY")
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    secret_url = "https://im.example.test/hook/never-log-this"
    delivery_id = "nod_failure"
    with session_factory() as session:
        session.add_all(
            [
                CollectionRunModel(run_id="run_notify_failure", job_id="job_notify", status="success"),
                IMChannel(
                    channel_id="im_failure",
                    channel_type="wecom",
                    webhook_url_encrypted=seal_webhook_url(secret_url),
                    enabled=True,
                ),
                IncidentModel(
                    incident_id="inc_failure",
                    title="Caddy config invalid",
                    severity="medium",
                    status="open",
                    asset_ids=["caddy-01"],
                    evidence={},
                ),
                NotificationOutboxEvent(
                    event_id="noe_failure",
                    incident_id="inc_failure",
                    source_run_id="run_notify_failure",
                    event_kind="new",
                    severity="medium",
                ),
                NotificationOutboxDelivery(
                    delivery_id=delivery_id,
                    event_id="noe_failure",
                    channel_id="im_failure",
                    status="queued",
                ),
            ]
        )
        session.commit()

    def failing_adapter(*args, **kwargs) -> None:
        raise RuntimeError(f"delivery failed for {secret_url}")

    with caplog.at_level(logging.ERROR), pytest.raises(
        notification_worker.IncidentNotificationDeliveryError,
        match="incident notification delivery failed",
    ):
        notification_worker.send_incident_notification(
            delivery_id,
            session_factory=session_factory,
            adapter=failing_adapter,
        )

    with session_factory() as session:
        stored_delivery = session.get(NotificationOutboxDelivery, delivery_id)
        assert stored_delivery is not None
        assert stored_delivery.status == "retryable"
        assert stored_delivery.attempts == 1
        assert stored_delivery.last_error_type == "RuntimeError"
        audit = session.scalar(select(SystemAuditLog).where(SystemAuditLog.event_type == "incident_notification_failed"))
        assert audit is not None
        assert audit.payload == {
            "delivery_id": delivery_id,
            "channel_id": "im_failure",
            "channel_type": "wecom",
            "incident_id": "inc_failure",
            "error_type": "RuntimeError",
        }
        assert "never-log-this" not in str(audit.payload)
    assert "never-log-this" not in caplog.text
    assert notification_worker.send_incident_notification_task.options["max_retries"] == 3

    for _ in range(2):
        with pytest.raises(notification_worker.IncidentNotificationDeliveryError):
            notification_worker.send_incident_notification(
                delivery_id,
                session_factory=session_factory,
                adapter=failing_adapter,
            )
    terminal = notification_worker.send_incident_notification(
        delivery_id,
        session_factory=session_factory,
        adapter=failing_adapter,
    )
    assert terminal == {"delivery_id": delivery_id, "status": "failed"}
    with session_factory() as session:
        stored_delivery = session.get(NotificationOutboxDelivery, delivery_id)
        assert stored_delivery.status == "failed"
        assert stored_delivery.attempts == 4


def test_publisher_does_not_overwrite_delivery_consumed_before_queued_mark(monkeypatch) -> None:
    from center.backend.app.worker import notifications as notification_worker

    monkeypatch.setenv("SMARTOPS_CENTER_ENCRYPTION_KEY", "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY")
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    adapter_calls: list[str] = []
    delivery_id = "nod_publish_consume_race"
    with session_factory() as session:
        _add_notification_delivery_fixture(
            session,
            delivery_id=delivery_id,
            event_id="noe_publish_consume_race",
            run_id="run_publish_consume_race",
            channel_id="im_publish_consume_race",
            incident_id="inc_publish_consume_race",
            status="pending",
        )

        def consume_immediately(published_delivery_id: str) -> None:
            response = notification_worker.send_incident_notification(
                published_delivery_id,
                session_factory=session_factory,
                adapter=lambda *_args: adapter_calls.append(published_delivery_id),
            )
            assert response == {"delivery_id": delivery_id, "status": "delivered"}

        queued = publish_notification_deliveries(session, [delivery_id], publish=consume_immediately)

        session.expire_all()
        delivery = session.get(NotificationOutboxDelivery, delivery_id)
        assert queued == []
        assert delivery.status == "delivered"
        assert delivery.attempts == 1
        assert adapter_calls == [delivery_id]


def test_two_notification_actors_atomically_claim_one_delivery(monkeypatch, tmp_path) -> None:
    from center.backend.app.worker import notifications as notification_worker

    monkeypatch.setenv("SMARTOPS_CENTER_ENCRYPTION_KEY", "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY")
    database_path = tmp_path / "notification-claim.db"
    engine = create_engine(
        f"sqlite+pysqlite:///{database_path}",
        connect_args={"check_same_thread": False, "timeout": 5},
        future=True,
    )
    session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)
    initialize_database(engine)
    delivery_id = "nod_atomic_claim"
    with session_factory() as session:
        _add_notification_delivery_fixture(
            session,
            delivery_id=delivery_id,
            event_id="noe_atomic_claim",
            run_id="run_atomic_claim",
            channel_id="im_atomic_claim",
            incident_id="inc_atomic_claim",
            status="queued",
        )

    adapter_started = threading.Event()
    release_adapter = threading.Event()
    adapter_calls: list[str] = []

    def blocking_adapter(*_args) -> None:
        adapter_calls.append(delivery_id)
        adapter_started.set()
        assert release_adapter.wait(timeout=5)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(
            notification_worker.send_incident_notification,
            delivery_id,
            session_factory=session_factory,
            adapter=blocking_adapter,
        )
        assert adapter_started.wait(timeout=5)
        duplicate = pool.submit(
            notification_worker.send_incident_notification,
            delivery_id,
            session_factory=session_factory,
            adapter=blocking_adapter,
        )
        assert duplicate.result(timeout=5) == {"delivery_id": delivery_id, "status": "ignored"}
        release_adapter.set()
        assert first.result(timeout=5) == {"delivery_id": delivery_id, "status": "delivered"}

    assert adapter_calls == [delivery_id]
    with session_factory() as session:
        delivery = session.get(NotificationOutboxDelivery, delivery_id)
        assert delivery.status == "delivered"
        assert delivery.attempts == 1


def _add_notification_delivery_fixture(
    session,
    *,
    delivery_id: str,
    event_id: str,
    run_id: str,
    channel_id: str,
    incident_id: str,
    status: str,
) -> None:
    session.add_all(
        [
            CollectionRunModel(run_id=run_id, job_id="job_notify", status="success"),
            IMChannel(
                channel_id=channel_id,
                channel_type="feishu",
                webhook_url_encrypted=seal_webhook_url(f"https://im.example.test/hook/{channel_id}"),
                enabled=True,
            ),
            IncidentModel(
                incident_id=incident_id,
                title="Atomic notification",
                severity="high",
                status="open",
                asset_ids=["asset-01"],
                evidence={},
            ),
            NotificationOutboxEvent(
                event_id=event_id,
                incident_id=incident_id,
                source_run_id=run_id,
                event_kind="new",
                severity="high",
            ),
            NotificationOutboxDelivery(
                delivery_id=delivery_id,
                event_id=event_id,
                channel_id=channel_id,
                status=status,
            ),
        ]
    )
    session.commit()


def _nginx_5xx_result(run_id: str, asset_id: str, tmp_path):
    def fake_executor(_asset_id: str, command: str, timeout: int) -> CommandOutput:
        if "access.log" in command:
            return CommandOutput(stdout='10.0.0.1 - - "GET /api" 502\n', stderr="", exit_code=0)
        return CommandOutput(stdout="healthy\nSMARTOPS_EXIT_CODE=0\n", stderr="", exit_code=0)

    return StaticTemplateCollector(FileRawLogStore(tmp_path), fake_executor).run_template(
        collection_run_id=run_id,
        asset_id=asset_id,
        asset_type="nginx",
        template=NGINX_BASIC_COLLECT,
    )
