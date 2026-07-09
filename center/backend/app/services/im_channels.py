from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from aiops_common.crypto import b64url_decode, b64url_encode

from center.backend.app.models import IMChannel, SystemAuditLog
from center.backend.app.schemas import IMChannelCreate


class IMChannelRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def list(self) -> list[IMChannel]:
        return list(self.session.scalars(select(IMChannel).order_by(IMChannel.channel_id)))

    def get(self, channel_id: str) -> IMChannel | None:
        return self.session.get(IMChannel, channel_id)

    def create(self, payload: IMChannelCreate) -> IMChannel:
        channel = IMChannel(
            channel_id=self._next_channel_id(),
            channel_type=payload.channel_type,
            webhook_url_encrypted=seal_webhook_url(payload.webhook_url),
            signing_secret_encrypted=seal_webhook_url(payload.signing_secret) if payload.signing_secret else None,
            enabled=payload.enabled,
        )
        self.session.add(channel)
        self.session.add(
            SystemAuditLog(
                event_type="im_channel_created",
                payload={"channel_id": channel.channel_id, "channel_type": channel.channel_type, "enabled": channel.enabled},
            )
        )
        self.session.commit()
        self.session.refresh(channel)
        return channel

    def _next_channel_id(self) -> str:
        count = int(self.session.scalar(select(func.count()).select_from(IMChannel)) or 0)
        return f"im_{count + 1:06d}"


def im_channel_to_dict(channel: IMChannel) -> dict[str, object]:
    return {
        "channel_id": channel.channel_id,
        "channel_type": channel.channel_type,
        "enabled": channel.enabled,
        "has_signing_secret": bool(channel.signing_secret_encrypted),
    }


def seal_webhook_url(webhook_url: str) -> str:
    return f"enc:v1:{b64url_encode(webhook_url.encode('utf-8'))}"


def open_webhook_url(sealed: str) -> str:
    prefix = "enc:v1:"
    if not sealed.startswith(prefix):
        raise ValueError("unsupported webhook URL envelope")
    return b64url_decode(sealed.removeprefix(prefix)).decode("utf-8")


def open_signing_secret(sealed: str | None) -> str | None:
    if not sealed:
        return None
    return open_webhook_url(sealed)
