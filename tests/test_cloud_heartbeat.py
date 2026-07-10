from __future__ import annotations

from typing import Any

from center.backend.app.services.cloud_heartbeat import HTTPCloudHeartbeatClient


def test_cloud_heartbeat_client_sends_installation_token_and_runtime_usage() -> None:
    captured: dict[str, Any] = {}

    def transport(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int) -> dict[str, Any]:
        captured.update(url=url, headers=headers, payload=payload, timeout=timeout)
        return {
            "installation_id": "inst_000001",
            "heartbeat_status": "active",
            "last_heartbeat_at": "2026-07-10T10:00:00+00:00",
        }

    result = HTTPCloudHeartbeatClient("https://cloud.smartops.test", transport=transport).send(
        installation_id="inst_000001",
        signed_token="installation-token",
        asset_count=7,
        center_version="0.2.0",
        enabled_features=["collection", "ai_analysis"],
    )

    assert captured["url"] == "https://cloud.smartops.test/api/cloud/installations/inst_000001/heartbeat"
    assert captured["headers"]["Authorization"] == "Bearer installation-token"
    assert captured["payload"] == {
        "asset_count": 7,
        "center_version": "0.2.0",
        "enabled_features": ["collection", "ai_analysis"],
    }
    assert result.status == "active"
    assert result.last_heartbeat_at == "2026-07-10T10:00:00+00:00"
