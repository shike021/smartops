from __future__ import annotations

import json
from typing import Any
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


WECHAT_ILINK_BASE_URL = "https://ilinkai.weixin.qq.com"


class WeChatILinkError(ValueError):
    pass


def begin_qr_login() -> dict[str, str]:
    payload = _request_json(
        f"{WECHAT_ILINK_BASE_URL}/ilink/bot/get_bot_qrcode?{urlencode({'bot_type': '3'})}",
        method="GET",
    )
    ticket = _pick(payload, "qrcode", "qrcode_id", "qr_code")
    if not ticket:
        raise WeChatILinkError("微信 iLink 未返回二维码标识")
    return {
        "qrcode": ticket,
        "qrcode_url": _pick(payload, "qrcode_url", "qr_code_url") or "",
        "expires_in": _pick(payload, "expires_in") or "",
    }


def poll_qr_login(qrcode: str) -> tuple[str, dict[str, str] | None]:
    payload = _request_json(
        f"{WECHAT_ILINK_BASE_URL}/ilink/bot/get_qrcode_status?{urlencode({'qrcode': qrcode})}",
        method="GET",
    )
    status = _pick(payload, "status", "qrcode_status").lower()
    token = _pick(payload, "bot_token")
    bot_id = _pick(payload, "ilink_bot_id", "bot_id")
    base_url = _pick(payload, "baseurl", "base_url")
    if token and bot_id and base_url:
        return "connected", {"bot_token": token, "ilink_bot_id": bot_id, "base_url": base_url}
    if status in {"expired", "timeout", "invalid"}:
        return "expired", None
    return "pending", None


def _request_json(url: str, *, method: str) -> dict[str, Any]:
    request = Request(url, headers={"Accept": "application/json"}, method=method)
    try:
        with urlopen(request, timeout=15) as response:
            parsed = json.loads(response.read().decode("utf-8"))
    except (URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise WeChatILinkError("微信 iLink 服务不可用") from exc
    return parsed if isinstance(parsed, dict) else {}


def _pick(payload: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = payload.get(key)
        if value is not None and str(value):
            return str(value)
    return ""
