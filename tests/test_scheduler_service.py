from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from aiops_common.license import LicenseClaims
from center.backend.app.db.session import create_sqlite_memory_session_factory, initialize_database
from center.backend.app.models import Asset
from center.backend.app.scheduler.service import run_heartbeat_cycle
from center.backend.app.services.cloud_heartbeat import CloudHeartbeatResult
from center.backend.app.services.licenses import LicenseStatusRepository


def test_scheduler_heartbeat_uses_persisted_installation_token_and_asset_count() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    client = _RecordingHeartbeatClient()
    now = datetime.now(timezone.utc)
    claims = LicenseClaims(
        license_id="lic_scheduler",
        customer_id="cust_scheduler",
        partner_id="partner_scheduler",
        installation_id="inst_scheduler",
        max_assets=20,
        enabled_features=["collection", "weekly_report"],
        allowed_modes=["playbook"],
        issued_at=now - timedelta(minutes=1),
        expires_at=now + timedelta(days=30),
        grace_period_days=7,
    )

    with session_factory() as session:
        LicenseStatusRepository(session).upsert(claims, "active", now, signed_license_token="signed-installation-token")
        session.add(Asset(asset_id="asset_000001", hostname="web-01", ip="10.0.0.10", asset_type="nginx", os_type="linux"))
        session.commit()

        result = run_heartbeat_cycle(session, client, center_version="0.2.0")

        assert result.status == "active"
        assert client.calls == [
            {
                "installation_id": "inst_scheduler",
                "signed_token": "signed-installation-token",
                "asset_count": 1,
                "center_version": "0.2.0",
                "enabled_features": ["collection", "weekly_report"],
            }
        ]


class _RecordingHeartbeatClient:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def send(self, **payload: Any) -> CloudHeartbeatResult:
        self.calls.append(payload)
        return CloudHeartbeatResult(status="active", last_heartbeat_at="2026-07-10T12:00:00+00:00")
