from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import inspect, select

from center.backend.app.db.session import create_sqlite_memory_session_factory as create_center_session_factory
from center.backend.app.db.session import initialize_database as initialize_center_database
from center.backend.app.models import Asset, Base as CenterBase, CollectionJob
from cloud.backend.app.db.session import create_sqlite_memory_session_factory as create_cloud_session_factory
from cloud.backend.app.db.session import initialize_database as initialize_cloud_database
from cloud.backend.app.models import Base as CloudBase, License, PackageSignature


def test_center_database_metadata_contains_commercial_v1_core_tables() -> None:
    expected_tables = {
        "users",
        "roles",
        "assets",
        "credentials",
        "collection_jobs",
        "collection_runs",
        "log_events",
        "incidents",
        "ai_analysis_records",
        "approval_requests",
        "action_runs",
        "weekly_reports",
        "im_channels",
        "license_status",
        "system_audit_logs",
    }

    assert expected_tables.issubset(set(CenterBase.metadata.tables))


def test_center_database_can_initialize_and_persist_asset_and_collection_job() -> None:
    engine, session_factory = create_center_session_factory()
    initialize_center_database(engine)

    assert {"assets", "collection_jobs"}.issubset(set(inspect(engine).get_table_names()))

    with session_factory() as session:
        asset = Asset(asset_id="asset_001", hostname="web-gateway-01", ip="10.0.0.10", asset_type="nginx")
        job = CollectionJob(job_id="job_001", name="nginx collect", asset_ids=["asset_001"], template_id="nginx_basic_collect")
        session.add_all([asset, job])
        session.commit()

    with session_factory() as session:
        assert session.scalar(select(Asset.hostname).where(Asset.asset_id == "asset_001")) == "web-gateway-01"
        assert session.scalar(select(CollectionJob.template_id).where(CollectionJob.job_id == "job_001")) == "nginx_basic_collect"


def test_cloud_database_metadata_contains_authorization_core_tables() -> None:
    expected_tables = {
        "customers",
        "partners",
        "licenses",
        "installations",
        "installation_heartbeats",
        "package_signatures",
        "cloud_audit_logs",
    }

    assert expected_tables.issubset(set(CloudBase.metadata.tables))


def test_cloud_database_can_initialize_and_persist_license_and_package_signature() -> None:
    engine, session_factory = create_cloud_session_factory()
    initialize_cloud_database(engine)

    assert {"licenses", "package_signatures"}.issubset(set(inspect(engine).get_table_names()))

    with session_factory() as session:
        license_record = License(
            license_id="lic_001",
            customer_id="cust_001",
            partner_id="partner_001",
            license_key_hash="hash",
            max_assets=500,
            enabled_features=["collection"],
            allowed_modes=["playbook"],
            status="active",
            expires_at=datetime(2026, 8, 1, tzinfo=timezone.utc),
        )
        package_signature = PackageSignature(
            package_id="pkg_001",
            package_type="playbook",
            version="0.1.0",
            signature="dev-release-signature",
        )
        session.add_all([license_record, package_signature])
        session.commit()

    with session_factory() as session:
        assert session.scalar(select(License.max_assets).where(License.license_id == "lic_001")) == 500
        assert session.scalar(select(PackageSignature.package_type).where(PackageSignature.package_id == "pkg_001")) == "playbook"
