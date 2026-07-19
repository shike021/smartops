from __future__ import annotations

from datetime import datetime
import json
import logging
import os
from threading import Event, Thread
from time import sleep
from typing import Any
from urllib.error import URLError
from urllib.request import Request, urlopen

from sqlalchemy import select
from websockets.sync.client import connect

from aiops_common.secret_envelope import open_secret
from center.backend.app.db.session import SessionLocal
from center.backend.app.models import DirectIMConnection, DirectIMOutboundDelivery, DirectIMUserBinding
from center.backend.app.services.direct_im import open_direct_im_config


LOGGER = logging.getLogger(__name__)
QQ_TOKEN_URL = "https://bots.qq.com/app/getAppAccessToken"
QQ_GATEWAY_URL = "https://api.sgroup.qq.com/gateway/bot"


def qq_event_to_inbound(connection_id: str, event: dict[str, Any]) -> dict[str, str] | None:
    if event.get("t") != "C2C_MESSAGE_CREATE":
        return None
    data = event.get("d") if isinstance(event.get("d"), dict) else {}
    author = data.get("author") if isinstance(data.get("author"), dict) else {}
    event_id = _string(data.get("id"))
    sender_id = _string(author.get("user_openid"))
    text = _string(data.get("content")).strip()
    if not event_id or not sender_id or not text:
        return None
    return {
        "connection_id": connection_id,
        "event_id": event_id,
        "sender_id": sender_id,
        "sender_name": _string(author.get("username") or author.get("user_name")),
        "conversation_id": sender_id,
        "text": text,
        "context_token": event_id,
    }


def wechat_update_to_inbound(connection_id: str, update: dict[str, Any]) -> dict[str, str] | None:
    if update.get("message_type") != "text":
        return None
    text_data = update.get("text") if isinstance(update.get("text"), dict) else {}
    event_id = _string(update.get("message_id") or update.get("msg_id"))
    sender_id = _string(update.get("from_user_id") or update.get("from_user"))
    text = _string(text_data.get("content") or update.get("content")).strip()
    context_token = _string(update.get("context_token"))
    if not event_id or not sender_id or not text or not context_token:
        return None
    return {
        "connection_id": connection_id,
        "event_id": event_id,
        "sender_id": sender_id,
        "sender_name": _string(update.get("from_user_name") or update.get("nickname")),
        "conversation_id": sender_id,
        "text": text,
        "context_token": context_token,
    }


class DirectIMGateway:
    def __init__(self) -> None:
        self._stopped = Event()
        self._threads: dict[str, Thread] = {}

    def run_forever(self) -> None:
        while not self._stopped.is_set():
            for connection in self._connections():
                if connection.connection_id not in self._threads or not self._threads[connection.connection_id].is_alive():
                    thread = Thread(target=self._run_connection, args=(connection.connection_id,), daemon=True)
                    self._threads[connection.connection_id] = thread
                    thread.start()
            self._deliver_pending_messages()
            self._stopped.wait(3)

    def stop(self) -> None:
        self._stopped.set()

    def _connections(self) -> list[DirectIMConnection]:
        with SessionLocal() as session:
            return list(session.scalars(select(DirectIMConnection).where(DirectIMConnection.enabled.is_(True))))

    def _run_connection(self, connection_id: str) -> None:
        while not self._stopped.is_set():
            with SessionLocal() as session:
                connection = session.get(DirectIMConnection, connection_id)
                if connection is None or not connection.enabled:
                    return
                config = open_direct_im_config(connection)
            try:
                if connection.platform == "qq":
                    if not config:
                        return
                    self._run_qq(connection_id, config)
                elif connection.platform == "wechat":
                    if not config:
                        return
                    self._run_wechat(connection_id, config)
                else:
                    return
            except Exception as exc:  # Gateway must keep reconnecting after transient provider failures.
                LOGGER.warning("direct IM connection %s failed: %s", connection_id, type(exc).__name__)
                self._set_connection_state(connection_id, "error", type(exc).__name__)
                self._stopped.wait(5)

    def _run_qq(self, connection_id: str, config: dict[str, str]) -> None:
        token_payload = _json_request(
            QQ_TOKEN_URL,
            method="POST",
            payload={"appId": config["app_id"], "clientSecret": config["app_secret"]},
        )
        access_token = _string(token_payload.get("access_token"))
        if not access_token:
            raise RuntimeError("qq_access_token_missing")
        gateway_payload = _json_request(
            config.get("gateway_url") or QQ_GATEWAY_URL,
            headers={"Authorization": f"QQBot {access_token}"},
        )
        gateway_url = _string(gateway_payload.get("url"))
        if not gateway_url:
            raise RuntimeError("qq_gateway_url_missing")
        intents = int(config.get("intents") or str(1 << 25))
        with connect(gateway_url, open_timeout=15, close_timeout=5) as websocket:
            hello = _receive_json(websocket.recv())
            heartbeat_interval = int((hello.get("d") or {}).get("heartbeat_interval") or 45_000) / 1000
            websocket.send(json.dumps({"op": 2, "d": {"token": f"QQBot {access_token}", "intents": intents, "shard": [0, 1]}}))
            self._set_connection_state(connection_id, "connected", None)
            last_heartbeat = 0.0
            while not self._stopped.is_set():
                try:
                    event = _receive_json(websocket.recv(timeout=min(heartbeat_interval, 10)))
                except TimeoutError:
                    event = {}
                if event.get("op") == 1:
                    websocket.send(json.dumps({"op": 1, "d": None}))
                    continue
                inbound = qq_event_to_inbound(connection_id, event)
                if inbound:
                    reply = _send_inbound_to_center(inbound)
                    _send_qq_message(access_token, inbound["sender_id"], inbound["context_token"], _string(reply.get("reply_text")))
                last_heartbeat += 10
                if last_heartbeat >= heartbeat_interval:
                    websocket.send(json.dumps({"op": 1, "d": None}))
                    last_heartbeat = 0

    def _run_wechat(self, connection_id: str, config: dict[str, str]) -> None:
        base_url = config["base_url"].rstrip("/")
        cursor = config.get("cursor", "")
        self._set_connection_state(connection_id, "connected", None)
        while not self._stopped.is_set():
            payload = _json_request(
                f"{base_url}/ilink/bot/getupdates",
                method="POST",
                payload={"cursor": cursor, "timeout": 30},
                headers=_wechat_headers(config),
            )
            cursor = _string(payload.get("cursor") or payload.get("next_cursor") or cursor)
            updates = payload.get("updates") if isinstance(payload.get("updates"), list) else []
            for update in updates:
                if not isinstance(update, dict):
                    continue
                inbound = wechat_update_to_inbound(connection_id, update)
                if not inbound:
                    continue
                reply = _send_inbound_to_center(inbound)
                _send_wechat_message(config, inbound["sender_id"], inbound["context_token"], _string(reply.get("reply_text")))

    def _deliver_pending_messages(self) -> None:
        with SessionLocal() as session:
            deliveries = list(
                session.scalars(
                    select(DirectIMOutboundDelivery)
                    .where(DirectIMOutboundDelivery.status == "pending")
                    .order_by(DirectIMOutboundDelivery.created_at)
                    .limit(20)
                )
            )
            for delivery in deliveries:
                connection = session.get(DirectIMConnection, delivery.connection_id)
                binding = session.get(DirectIMUserBinding, delivery.binding_id)
                if connection is None or binding is None or not binding.is_active or not binding.external_user_id:
                    delivery.status = "failed"
                    delivery.last_error = "binding_unavailable"
                    continue
                try:
                    config = open_direct_im_config(connection)
                    if connection.platform == "qq":
                        token_payload = _json_request(QQ_TOKEN_URL, method="POST", payload={"appId": config["app_id"], "clientSecret": config["app_secret"]})
                        _send_qq_message(_string(token_payload.get("access_token")), binding.external_user_id, None, delivery.text)
                    elif connection.platform == "wechat" and binding.last_context_token_encrypted:
                        _send_wechat_message(config, binding.external_user_id, open_secret(binding.last_context_token_encrypted), delivery.text)
                    else:
                        raise RuntimeError("delivery_context_unavailable")
                    delivery.status = "sent"
                    delivery.delivered_at = datetime.utcnow()
                    delivery.last_error = None
                except Exception as exc:
                    delivery.attempts += 1
                    delivery.last_error = type(exc).__name__
                    if delivery.attempts >= 4:
                        delivery.status = "failed"
            session.commit()

    @staticmethod
    def _set_connection_state(connection_id: str, status: str, last_error: str | None) -> None:
        with SessionLocal() as session:
            connection = session.get(DirectIMConnection, connection_id)
            if connection is not None:
                connection.status = status
                connection.last_error = last_error
                session.commit()


def _send_inbound_to_center(payload: dict[str, str]) -> dict[str, Any]:
    base_url = os.getenv("SMARTOPS_CENTER_INTERNAL_URL", "http://center-backend:8000").rstrip("/")
    return _json_request(
        f"{base_url}/api/internal/im/direct-messages",
        method="POST",
        payload=payload,
        headers={"Authorization": f"Bearer {os.environ['SMARTOPS_IM_BRIDGE_TOKEN']}"},
    )


def _send_qq_message(access_token: str, user_openid: str, msg_id: str | None, text: str) -> None:
    if not access_token or not text:
        return
    payload: dict[str, Any] = {"content": text[:4000], "msg_type": 0}
    if msg_id:
        payload["msg_id"] = msg_id
    _json_request(
        f"https://api.sgroup.qq.com/v2/users/{user_openid}/messages",
        method="POST",
        payload=payload,
        headers={"Authorization": f"QQBot {access_token}"},
    )


def _send_wechat_message(config: dict[str, str], user_id: str, context_token: str, text: str) -> None:
    _json_request(
        f"{config['base_url'].rstrip('/')}/ilink/bot/sendmessage",
        method="POST",
        payload={"to_user_id": user_id, "context_token": context_token, "message_type": "text", "text": {"content": text[:2000]}},
        headers=_wechat_headers(config),
    )


def _wechat_headers(config: dict[str, str]) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {config['bot_token']}",
        "AuthorizationType": "ilink_bot_token",
        "X-WECHAT-UIN": config["ilink_bot_id"],
    }


def _json_request(
    url: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    request_headers = {"Accept": "application/json", **(headers or {})}
    if body is not None:
        request_headers["Content-Type"] = "application/json"
    request = Request(url, data=body, headers=request_headers, method=method)
    try:
        with urlopen(request, timeout=35) as response:
            decoded = json.loads(response.read().decode("utf-8"))
    except (URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise RuntimeError("provider_request_failed") from exc
    return decoded if isinstance(decoded, dict) else {}


def _receive_json(value: str | bytes) -> dict[str, Any]:
    parsed = json.loads(value)
    return parsed if isinstance(parsed, dict) else {}


def _string(value: Any) -> str:
    return str(value) if value is not None else ""


def main() -> None:
    logging.basicConfig(level=os.getenv("SMARTOPS_LOG_LEVEL", "INFO"))
    DirectIMGateway().run_forever()


if __name__ == "__main__":
    main()
