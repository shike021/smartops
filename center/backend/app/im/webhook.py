from __future__ import annotations

import json
from typing import Any, Callable
from urllib import request
from urllib.error import HTTPError, URLError


WebhookTransport = Callable[[str, dict[str, Any], int], int]


class IMWebhookError(Exception):
    pass


def build_approval_message(title: str, approval_url: str, risk_level: str) -> dict[str, str]:
    return {
        "title": title,
        "risk_level": risk_level,
        "approval_url": approval_url,
    }


def send_webhook(
    channel_type: str,
    webhook_url: str,
    message: dict[str, str],
    transport: WebhookTransport | None = None,
    timeout_seconds: int = 10,
) -> None:
    sender = transport or _urllib_transport
    status_code = sender(webhook_url, build_webhook_payload(channel_type, message), timeout_seconds)
    if status_code >= 400:
        raise IMWebhookError(f"IM webhook returned HTTP {status_code}")


def build_webhook_payload(channel_type: str, message: dict[str, str]) -> dict[str, Any]:
    text = "\n".join(
        [
            message["title"],
            f"Risk: {message['risk_level']}",
            f"Approval: {message['approval_url']}",
        ]
    )
    if channel_type == "feishu":
        return {"msg_type": "text", "content": {"text": text}}
    if channel_type in {"dingtalk", "wecom"}:
        return {"msgtype": "text", "text": {"content": text}}
    raise IMWebhookError(f"unsupported IM channel type: {channel_type}")


def _urllib_transport(webhook_url: str, payload: dict[str, Any], timeout_seconds: int) -> int:
    body = json.dumps(payload).encode("utf-8")
    http_request = request.Request(
        webhook_url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with request.urlopen(http_request, timeout=timeout_seconds) as response:
            return response.status
    except HTTPError as exc:
        return exc.code
    except URLError as exc:
        raise IMWebhookError(f"IM webhook request failed: {exc.reason}") from exc
