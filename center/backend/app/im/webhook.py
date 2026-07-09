from __future__ import annotations

import base64
import hashlib
import hmac
import json
from typing import Any, Callable
from time import time
from urllib import parse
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
    signing_secret: str | None = None,
    transport: WebhookTransport | None = None,
    timeout_seconds: int = 10,
) -> None:
    sender = transport or _urllib_transport
    delivery_url, payload = build_webhook_delivery(channel_type, webhook_url, message, signing_secret)
    status_code = sender(delivery_url, payload, timeout_seconds)
    if status_code >= 400:
        raise IMWebhookError(f"IM webhook returned HTTP {status_code}")


def build_webhook_delivery(
    channel_type: str,
    webhook_url: str,
    message: dict[str, str],
    signing_secret: str | None = None,
) -> tuple[str, dict[str, Any]]:
    timestamp = int(time())
    payload = build_webhook_payload(channel_type, message)
    if not signing_secret:
        return webhook_url, payload
    if channel_type == "feishu":
        payload["timestamp"] = str(timestamp)
        payload["sign"] = _feishu_sign(timestamp, signing_secret)
        return webhook_url, payload
    if channel_type == "dingtalk":
        signed_url = _append_dingtalk_sign(webhook_url, timestamp * 1000, signing_secret)
        return signed_url, payload
    return webhook_url, payload


def build_webhook_payload(channel_type: str, message: dict[str, str]) -> dict[str, Any]:
    text = "\n".join(
        [
            message["title"],
            f"风险等级：{message['risk_level']}",
            f"审批链接：{message['approval_url']}",
        ]
    )
    if channel_type == "feishu":
        return {"msg_type": "text", "content": {"text": text}}
    if channel_type in {"dingtalk", "wecom"}:
        return {"msgtype": "text", "text": {"content": text}}
    raise IMWebhookError(f"unsupported IM channel type: {channel_type}")


def _feishu_sign(timestamp: int, secret: str) -> str:
    string_to_sign = f"{timestamp}\n{secret}".encode("utf-8")
    digest = hmac.new(string_to_sign, b"", digestmod=hashlib.sha256).digest()
    return base64.b64encode(digest).decode("utf-8")


def _append_dingtalk_sign(webhook_url: str, timestamp_ms: int, secret: str) -> str:
    string_to_sign = f"{timestamp_ms}\n{secret}".encode("utf-8")
    digest = hmac.new(secret.encode("utf-8"), string_to_sign, digestmod=hashlib.sha256).digest()
    sign = parse.quote_plus(base64.b64encode(digest).decode("utf-8"))
    separator = "&" if "?" in webhook_url else "?"
    return f"{webhook_url}{separator}timestamp={timestamp_ms}&sign={sign}"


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
