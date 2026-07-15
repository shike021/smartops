from __future__ import annotations

import gzip
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timezone
from inspect import signature

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from aiops_common.rules import Incident
from center.backend.app.db.session import create_sqlite_memory_session_factory, initialize_database
from center.backend.app.models import Asset, CollectionJob, IMChannel, SystemAuditLog
from center.backend.app.models import CollectionRun as CollectionRunModel
from center.backend.app.models import Incident as IncidentModel
from center.backend.app.models import LogEvent as LogEventModel
from center.backend.app.collector.runner import CommandOutput, FileRawLogStore, StaticTemplateCollector
from center.backend.app.collector.templates import CADDY_BASIC_COLLECT, NGINX_BASIC_COLLECT, default_collection_templates
from center.backend.app.services.collection_execution import execute_collection_job
from center.backend.app.services.collection_results import persist_collection_result
from center.backend.app.services.im_channels import seal_webhook_url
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
        expected_command_count = len(NGINX_BASIC_COLLECT["commands"])
        assert stored_run.error_summary == f"asset_worker_failed: {expected_command_count}/{expected_command_count} commands failed"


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


def test_production_collection_message_factory_passes_real_database_ssh_executor(monkeypatch, tmp_path) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    observed: list[object] = []

    def recording_worker(*, session, run_id, raw_log_store, executor):
        observed.extend([session, run_id, raw_log_store, executor])
        return {"run_id": run_id, "status": "ignored"}

    monkeypatch.setattr(collection_worker, "SessionLocal", session_factory)
    monkeypatch.setattr(collection_worker, "initialize_database", lambda _engine: None)
    monkeypatch.setattr(collection_worker, "get_raw_log_store", lambda: FileRawLogStore(tmp_path))
    monkeypatch.setattr(collection_worker, "run_collection_job_worker", recording_worker)

    response = collection_worker.execute_collection_run_message("run_factory_real")

    assert response == {"run_id": "run_factory_real", "status": "ignored"}
    assert observed[1] == "run_factory_real"
    assert isinstance(observed[2], FileRawLogStore)
    assert isinstance(observed[3], DatabaseSSHCommandExecutor)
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


def test_persist_collection_result_publishes_new_incident_after_commit_to_enabled_channels(tmp_path, monkeypatch) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    published: list[tuple[str, str]] = []

    with session_factory() as session:
        session.add_all(
            [
                Asset(asset_id="asset_notify", hostname="notify", ip="10.0.0.81", asset_type="nginx", os_type="linux"),
                IMChannel(channel_id="enabled", channel_type="feishu", webhook_url_encrypted="sealed", enabled=True),
                IMChannel(channel_id="disabled", channel_type="wecom", webhook_url_encrypted="sealed", enabled=False),
            ]
        )
        session.commit()
        committed = False
        original_commit = session.commit

        def recording_commit() -> None:
            nonlocal committed
            original_commit()
            committed = True

        monkeypatch.setattr(session, "commit", recording_commit)

        def publish(channel_id: str, incident_id: str) -> None:
            assert committed is True
            with session_factory() as committed_session:
                assert committed_session.get(IncidentModel, incident_id) is not None
            published.append((channel_id, incident_id))

        persist_collection_result(
            session,
            job_id="job_notify",
            result=_nginx_5xx_result("run_notify_new", "asset_notify", tmp_path),
            publish_notification=publish,
        )

    assert published == [("enabled", "inc_nginx_5xx_detected_asset_notify")]


def test_persist_collection_result_notifies_only_on_creation_or_severity_upgrade(tmp_path) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    published: list[tuple[str, str]] = []

    with session_factory() as session:
        session.add_all(
            [
                Asset(asset_id="asset_change", hostname="change", ip="10.0.0.82", asset_type="nginx", os_type="linux"),
                IMChannel(channel_id="enabled", channel_type="dingtalk", webhook_url_encrypted="sealed", enabled=True),
            ]
        )
        session.commit()
        publisher = lambda *args: published.append(args)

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

    assert published == [
        ("enabled", "inc_nginx_5xx_detected_asset_change"),
        ("enabled", "inc_nginx_5xx_detected_asset_change"),
    ]


def test_notification_actor_loads_database_records_and_uses_configured_webhook_adapter(monkeypatch) -> None:
    from center.backend.app.worker import notifications as notification_worker

    monkeypatch.setenv("SMARTOPS_CENTER_ENCRYPTION_KEY", "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY")
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    deliveries: list[dict[str, object]] = []

    with session_factory() as session:
        session.add_all(
            [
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
        "im_real",
        "inc_real",
        session_factory=session_factory,
        adapter=recording_adapter,
    )

    assert response == {"channel_id": "im_real", "incident_id": "inc_real", "status": "sent"}
    assert deliveries == [
        {
            "channel_type": "feishu",
            "webhook_url": "https://im.example.test/hook/actor-secret",
            "message": {
                "title": "SmartOps 事件告警：Nginx service inactive",
                "risk_level": "high",
                "approval_url": "/incidents/inc_real",
            },
            "signing_secret": "signing-secret",
        }
    ]
    with session_factory() as session:
        audit = session.scalar(select(SystemAuditLog).where(SystemAuditLog.event_type == "incident_notification_sent"))
        assert audit is not None
        assert audit.payload == {"channel_id": "im_real", "channel_type": "feishu", "incident_id": "inc_real"}


def test_notification_actor_records_safe_failure_and_has_finite_retries(monkeypatch, caplog) -> None:
    from center.backend.app.worker import notifications as notification_worker

    monkeypatch.setenv("SMARTOPS_CENTER_ENCRYPTION_KEY", "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY")
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    secret_url = "https://im.example.test/hook/never-log-this"
    with session_factory() as session:
        session.add_all(
            [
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
            "im_failure",
            "inc_failure",
            session_factory=session_factory,
            adapter=failing_adapter,
        )

    with session_factory() as session:
        audit = session.scalar(select(SystemAuditLog).where(SystemAuditLog.event_type == "incident_notification_failed"))
        assert audit is not None
        assert audit.payload == {
            "channel_id": "im_failure",
            "channel_type": "wecom",
            "incident_id": "inc_failure",
            "error_type": "RuntimeError",
        }
        assert "never-log-this" not in str(audit.payload)
    assert "never-log-this" not in caplog.text
    assert notification_worker.send_incident_notification_task.options["max_retries"] == 3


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
