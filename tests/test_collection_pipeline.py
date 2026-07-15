from __future__ import annotations

import gzip
from datetime import timezone
from inspect import signature

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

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

    raw_path = tmp_path / "run_001" / "nginx-01" / "nginx_error_log.gz"
    assert events[0].raw_block_path == str(raw_path)
    with gzip.open(raw_path, "rt", encoding="utf-8") as raw_file:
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
    with gzip.open(tmp_path / "run_caddy_001" / "caddy-01" / "caddy_access_5xx.gz", "rt", encoding="utf-8") as raw_file:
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
        assert len(executed) == 6
        assert list(session.scalars(select(CollectionRunModel.run_id).where(CollectionRunModel.job_id == "job_exec_nginx"))) == [
            "run_000001",
            "run_000002",
        ]
        assert session.scalar(select(LogEventModel.event_id).where(LogEventModel.source_type == "nginx_error_log")) is not None
        assert session.get(IncidentModel, "inc_nginx_upstream_timeout_asset_exec_nginx") is not None


def test_collection_run_worker_claims_once_and_uses_one_run_for_multiple_assets(tmp_path) -> None:
    executed: list[tuple[str, str]] = []

    def fake_executor(asset_id: str, command: str, timeout: int) -> CommandOutput:
        executed.append((asset_id, command))
        return CommandOutput(stdout=f"ok {asset_id}\n", stderr="", exit_code=0)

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

        stored_run = session.get(CollectionRunModel, "run_worker_once")
        assert stored_run is not None
        assert stored_run.status == "success"
        assert (stored_run.total_assets, stored_run.success_assets, stored_run.failed_assets) == (2, 2, 0)
        assert stored_run.error_summary is None

        stored_events = list(session.scalars(select(LogEventModel).order_by(LogEventModel.asset_id, LogEventModel.source_type)))
        assert {event.asset_id for event in stored_events} == {"asset_worker_1", "asset_worker_2"}
        assert all(f"/{event.asset_id}/" in str(event.raw_block_path) for event in stored_events)
        assert (tmp_path / "run_worker_once" / "asset_worker_1" / "nginx_error_log.gz").is_file()
        assert (tmp_path / "run_worker_once" / "asset_worker_2" / "nginx_error_log.gz").is_file()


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
        assert stored_run.error_summary == "asset_worker_failed: 3/3 commands failed"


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

        def fail_with_broken_transaction(session, run, raw_log_store, executor):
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
