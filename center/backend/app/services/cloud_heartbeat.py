from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable, Protocol
from urllib import request
from urllib.error import HTTPError, URLError


CloudHeartbeatTransport = Callable[[str, dict[str, str], dict[str, Any], int], dict[str, Any]]


class CloudHeartbeatError(RuntimeError):
    pass


@dataclass(frozen=True)
class CloudHeartbeatResult:
    status: str
    last_heartbeat_at: str


class CloudHeartbeatClient(Protocol):
    def send(
        self,
        installation_id: str,
        signed_token: str,
        asset_count: int,
        center_version: str,
        enabled_features: list[str],
    ) -> CloudHeartbeatResult:
        ...


class HTTPCloudHeartbeatClient:
    def __init__(
        self,
        cloud_url: str,
        timeout_seconds: int = 15,
        transport: CloudHeartbeatTransport | None = None,
    ) -> None:
        self.cloud_url = cloud_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.transport = transport or _urllib_transport

    def send(
        self,
        installation_id: str,
        signed_token: str,
        asset_count: int,
        center_version: str,
        enabled_features: list[str],
    ) -> CloudHeartbeatResult:
        payload = {
            "asset_count": asset_count,
            "center_version": center_version,
            "enabled_features": enabled_features,
        }
        response = self.transport(
            f"{self.cloud_url}/api/cloud/installations/{installation_id}/heartbeat",
            {"Authorization": f"Bearer {signed_token}", "Content-Type": "application/json"},
            payload,
            self.timeout_seconds,
        )
        status = response.get("heartbeat_status")
        heartbeat_at = response.get("last_heartbeat_at")
        if not isinstance(status, str) or not isinstance(heartbeat_at, str):
            raise CloudHeartbeatError("云端心跳响应格式无效")
        return CloudHeartbeatResult(status=status, last_heartbeat_at=heartbeat_at)


def _urllib_transport(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int) -> dict[str, Any]:
    http_request = request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with request.urlopen(http_request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        raise CloudHeartbeatError(f"云端心跳返回 HTTP {exc.code}") from exc
    except URLError as exc:
        raise CloudHeartbeatError(f"云端心跳连接失败：{exc.reason}") from exc
    except json.JSONDecodeError as exc:
        raise CloudHeartbeatError("云端心跳返回了无效 JSON") from exc
