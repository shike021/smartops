from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from center.backend.app.models import Asset, AssetCredentialBinding, AssetNode, AssetPlatform
from center.backend.app.schemas import AssetCreate, AssetUpdate
from center.backend.app.services.asset_catalog import (
    DEFAULT_NODE_ID,
    AssetCatalogError,
    AssetNodeRepository,
    AssetPlatformRepository,
    asset_has_references,
    ensure_asset_catalog,
    record_asset_audit,
)
from center.backend.app.services.credentials import AssetCredentialBindingRepository, CredentialServiceError


class AssetRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def list(self) -> list[Asset]:
        ensure_asset_catalog(self.session)
        return list(self.session.scalars(select(Asset).order_by(Asset.created_at, Asset.asset_id)))

    def count(self) -> int:
        return int(self.session.scalar(select(func.count()).select_from(Asset)) or 0)

    def get(self, asset_id: str) -> Asset | None:
        return self.session.get(Asset, asset_id)

    def create(self, payload: AssetCreate) -> Asset:
        ensure_asset_catalog(self.session)
        try:
            platform, node = self._resolve_platform_and_node(payload.asset_type, payload.platform_id, payload.node_id, for_create=True)
            asset = Asset(
                asset_id=self._next_asset_id(),
                hostname=payload.hostname,
                ip=payload.ip,
                ssh_port=payload.ssh_port,
                asset_type=platform.platform_id,
                platform_id=platform.platform_id,
                node_id=node.node_id,
                os_type=payload.os_type,
                credential_id=None,
                tags=payload.tags,
                health_status="unknown",
            )
            self.session.add(asset)
            self.session.flush()
            if payload.credential_id:
                AssetCredentialBindingRepository(self.session).ensure_default_ssh_binding_in_transaction(
                    asset.asset_id,
                    payload.credential_id,
                )
            record_asset_audit(self.session, "asset_created", {"asset_id": asset.asset_id, "platform_id": platform.platform_id, "node_id": node.node_id})
            self.session.commit()
            self.session.refresh(asset)
            return asset
        except AssetCatalogError as exc:
            self._reject("asset_create_rejected", {"asset_type": payload.asset_type, "platform_id": payload.platform_id, "reason": exc.detail}, exc.status_code, exc.detail)
        except CredentialServiceError as exc:
            self._reject_after_rollback("asset_create_rejected", {"asset_type": payload.asset_type, "platform_id": payload.platform_id, "reason": exc.detail}, exc.status_code, exc.detail)
        raise AssertionError("unreachable")

    def update(self, asset_id: str, payload: AssetUpdate) -> Asset | None:
        ensure_asset_catalog(self.session)
        asset = self.get(asset_id)
        if asset is None:
            self._reject("asset_update_rejected", {"asset_id": asset_id, "reason": "not_found"}, 404, "资产不存在")
        assert asset is not None
        values = payload.model_dump(exclude_unset=True)
        credential_supplied = "credential_id" in values
        credential_id = values.pop("credential_id", None)
        try:
            if "asset_type" in values or "platform_id" in values or "node_id" in values:
                target_platform_id = values.get("platform_id") or values.get("asset_type") or asset.platform_id or asset.asset_type
                platform, node = self._resolve_platform_and_node(
                    target_platform_id,
                    target_platform_id,
                    values.get("node_id", asset.node_id),
                    for_create=False,
                )
                asset.asset_type = platform.platform_id
                asset.platform_id = platform.platform_id
                asset.node_id = node.node_id
            for field in ("hostname", "ip", "ssh_port", "os_type", "tags"):
                if field in values:
                    setattr(asset, field, values[field])
            if credential_supplied:
                bindings = AssetCredentialBindingRepository(self.session)
                if credential_id:
                    bindings.ensure_default_ssh_binding_in_transaction(asset_id, credential_id)
                else:
                    bindings.clear_default_ssh_binding_in_transaction(asset_id)
            record_asset_audit(self.session, "asset_updated", {"asset_id": asset_id, "fields": sorted(values)})
            self.session.commit()
            self.session.refresh(asset)
            return asset
        except AssetCatalogError as exc:
            self._reject("asset_update_rejected", {"asset_id": asset_id, "reason": exc.detail}, exc.status_code, exc.detail)
        except CredentialServiceError as exc:
            self._reject_after_rollback("asset_update_rejected", {"asset_id": asset_id, "reason": exc.detail}, exc.status_code, exc.detail)
        raise AssertionError("unreachable")

    def delete(self, asset_id: str) -> None:
        asset = self.get(asset_id)
        if asset is None:
            self._reject("asset_delete_rejected", {"asset_id": asset_id, "reason": "not_found"}, 404, "资产不存在")
        assert asset is not None
        reference = asset_has_references(self.session, asset_id)
        if reference:
            self._reject("asset_delete_rejected", {"asset_id": asset_id, "reason": reference}, 409, _delete_reference_message(reference))
        bindings = list(self.session.scalars(select(AssetCredentialBinding).where(AssetCredentialBinding.asset_id == asset_id)))
        for binding in bindings:
            self.session.delete(binding)
        asset.credential_id = None
        if bindings:
            record_asset_audit(
                self.session,
                "asset_credential_bindings_removed_for_asset_deletion",
                {"asset_id": asset_id, "binding_count": len(bindings)},
            )
        self.session.delete(asset)
        record_asset_audit(self.session, "asset_deleted", {"asset_id": asset_id, "binding_count": len(bindings)})
        self.session.commit()

    def to_dict(self, asset: Asset) -> dict[str, object]:
        return asset_to_dict(
            asset,
            self.session.get(AssetPlatform, asset.platform_id) if asset.platform_id else None,
            self.session.get(AssetNode, asset.node_id) if asset.node_id else None,
        )

    def _resolve_platform_and_node(
        self,
        asset_type: str | None,
        platform_id: str | None,
        node_id: str | None,
        *,
        for_create: bool,
    ) -> tuple[AssetPlatform, AssetNode]:
        resolved_id = platform_id or asset_type
        if not resolved_id:
            raise AssetCatalogError("必须提供资产类型或资产平台")
        if asset_type and platform_id and asset_type != platform_id:
            raise AssetCatalogError("资产类型与资产平台必须一致")
        platform = AssetPlatformRepository(self.session).get(resolved_id)
        if platform is None:
            raise AssetCatalogError("资产平台不存在")
        if for_create and not platform.enabled:
            raise AssetCatalogError("已停用的资产平台不能用于新资产", 409)
        node = AssetNodeRepository(self.session).get(node_id or DEFAULT_NODE_ID)
        if node is None:
            raise AssetCatalogError("资产节点不存在")
        return platform, node

    def _reject(self, event_type: str, payload: dict[str, object], status_code: int, detail: str) -> None:
        record_asset_audit(self.session, event_type, payload)
        self.session.commit()
        raise AssetCatalogError(detail, status_code)

    def _reject_after_rollback(self, event_type: str, payload: dict[str, object], status_code: int, detail: str) -> None:
        self.session.rollback()
        record_asset_audit(self.session, event_type, payload)
        self.session.commit()
        raise AssetCatalogError(detail, status_code)

    def _next_asset_id(self) -> str:
        return f"asset_{self.count() + 1:06d}"


def _delete_reference_message(reference: str) -> str:
    messages = {
        "asset_discovery": "资产仍关联登录探测记录，无法删除。请保留探测历史或先清理关联记录。",
        "credential_binding": "资产存在关联记录，无法删除",
        "collection_job": "资产仍被巡检任务引用，无法删除。请先在巡检任务中移除此资产。",
        "incident": "资产仍关联事件记录，无法删除。请保留历史记录或先处理关联事件。",
        "approval_execution": "资产仍关联审批或执行记录，无法删除。请保留历史记录或先处理关联审批。",
        "log_event": "资产仍关联巡检日志，无法删除。请保留历史记录或清理相关日志后再试。",
    }
    return messages.get(reference, "资产存在关联记录，无法删除。")


def asset_to_dict(
    asset: Asset,
    platform: AssetPlatform | None = None,
    node: AssetNode | None = None,
) -> dict[str, object]:
    return {
        "asset_id": asset.asset_id,
        "hostname": asset.hostname,
        "ip": asset.ip,
        "ssh_port": asset.ssh_port,
        "asset_type": asset.asset_type,
        "os_type": asset.os_type,
        "credential_id": asset.credential_id,
        "platform_id": asset.platform_id,
        "platform_name": platform.name if platform else None,
        "platform_category": platform.category if platform else None,
        "platform_capability_level": platform.capability_level if platform else None,
        "node_id": asset.node_id,
        "node_name": node.name if node else None,
        "node_path": node.path if node else None,
        "tags": asset.tags or [],
        "health_status": asset.health_status,
        "created_at": _iso(asset.created_at),
    }


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None
