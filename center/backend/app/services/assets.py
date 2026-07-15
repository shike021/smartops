from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from center.backend.app.models import Asset
from center.backend.app.schemas import AssetCreate


class AssetRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def list(self) -> list[Asset]:
        return list(self.session.scalars(select(Asset).order_by(Asset.created_at, Asset.asset_id)))

    def count(self) -> int:
        return int(self.session.scalar(select(func.count()).select_from(Asset)) or 0)

    def get(self, asset_id: str) -> Asset | None:
        return self.session.get(Asset, asset_id)

    def create(self, payload: AssetCreate) -> Asset:
        asset = Asset(
            asset_id=self._next_asset_id(),
            hostname=payload.hostname,
            ip=payload.ip,
            ssh_port=payload.ssh_port,
            asset_type=payload.asset_type,
            os_type=payload.os_type,
            credential_id=payload.credential_id,
            tags=payload.tags,
            health_status="unknown",
        )
        self.session.add(asset)
        self.session.commit()
        self.session.refresh(asset)
        return asset

    def _next_asset_id(self) -> str:
        return f"asset_{self.count() + 1:06d}"


def asset_to_dict(asset: Asset) -> dict[str, object]:
    return {
        "asset_id": asset.asset_id,
        "hostname": asset.hostname,
        "ip": asset.ip,
        "ssh_port": asset.ssh_port,
        "asset_type": asset.asset_type,
        "os_type": asset.os_type,
        "credential_id": asset.credential_id,
        "tags": asset.tags or [],
        "health_status": asset.health_status,
        "created_at": _iso(asset.created_at),
    }


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None
