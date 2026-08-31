from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from center.backend.app.models import (
    ApprovalRequest,
    Asset,
    AssetCredentialBinding,
    AssetDiscoveryJob,
    AssetEndpoint,
    AssetNode,
    AssetPlatform,
    CollectionJob,
    Incident,
    LogEvent,
)
from center.backend.app.schemas import AssetNodeCreate, AssetNodeUpdate, AssetPlatformCreate, AssetPlatformUpdate
from center.backend.app.services.audit import record_audit


DEFAULT_NODE_ID = "node_default"
DEFAULT_NODE_NAME = "默认组织"
PLATFORM_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
BUILTIN_PLATFORMS = (
    {
        "platform_id": "host_linux",
        "name": "Linux 主机",
        "category": "host",
        "protocols": ["SSH"],
        "default_port": 22,
        "field_schema": {},
        "capability_level": "execution",
    },
    {
        "platform_id": "nginx",
        "name": "Nginx",
        "category": "web",
        "protocols": ["SSH"],
        "default_port": 22,
        "field_schema": {},
        "capability_level": "execution",
    },
    {
        "platform_id": "caddy",
        "name": "Caddy",
        "category": "web",
        "protocols": ["SSH"],
        "default_port": 22,
        "field_schema": {},
        "capability_level": "execution",
    },
    {
        "platform_id": "windows_server",
        "name": "Windows Server",
        "category": "host",
        "protocols": ["WinRM"],
        "default_port": 5986,
        "field_schema": {},
        "capability_level": "managed",
    },
    {
        "platform_id": "routeros",
        "name": "RouterOS",
        "category": "network",
        "protocols": ["SSH", "ROUTEROS_API_TLS"],
        "default_port": 22,
        "field_schema": {},
        "capability_level": "execution",
    },
    {
        "platform_id": "host_unix",
        "name": "Unix 主机",
        "category": "host",
        "protocols": ["SSH"],
        "default_port": 22,
        "field_schema": {},
        "capability_level": "managed",
    },
    {
        "platform_id": "mysql",
        "name": "MySQL/MariaDB",
        "category": "database",
        "protocols": ["MySQL"],
        "default_port": 3306,
        "field_schema": {},
        "capability_level": "managed",
    },
    {
        "platform_id": "postgresql",
        "name": "PostgreSQL",
        "category": "database",
        "protocols": ["PostgreSQL"],
        "default_port": 5432,
        "field_schema": {},
        "capability_level": "managed",
    },
    {
        "platform_id": "sql_server",
        "name": "SQL Server",
        "category": "database",
        "protocols": ["MSSQL"],
        "default_port": 1433,
        "field_schema": {},
        "capability_level": "managed",
    },
    {
        "platform_id": "oracle",
        "name": "Oracle",
        "category": "database",
        "protocols": ["Oracle"],
        "default_port": 1521,
        "field_schema": {},
        "capability_level": "managed",
    },
    {
        "platform_id": "redis",
        "name": "Redis",
        "category": "database",
        "protocols": ["Redis"],
        "default_port": 6379,
        "field_schema": {},
        "capability_level": "managed",
    },
    {
        "platform_id": "mongodb",
        "name": "MongoDB",
        "category": "database",
        "protocols": ["MongoDB"],
        "default_port": 27017,
        "field_schema": {},
        "capability_level": "managed",
    },
    {
        "platform_id": "apache_httpd",
        "name": "Apache HTTP Server",
        "category": "web",
        "protocols": ["SSH"],
        "default_port": 22,
        "field_schema": {},
        "capability_level": "managed",
    },
    {
        "platform_id": "tomcat",
        "name": "Tomcat",
        "category": "middleware",
        "protocols": ["SSH"],
        "default_port": 22,
        "field_schema": {},
        "capability_level": "managed",
    },
    {
        "platform_id": "haproxy",
        "name": "HAProxy",
        "category": "web",
        "protocols": ["SSH"],
        "default_port": 22,
        "field_schema": {},
        "capability_level": "managed",
    },
    {
        "platform_id": "rabbitmq",
        "name": "RabbitMQ",
        "category": "middleware",
        "protocols": ["AMQP"],
        "default_port": 5672,
        "field_schema": {},
        "capability_level": "managed",
    },
    {
        "platform_id": "kafka",
        "name": "Kafka",
        "category": "middleware",
        "protocols": ["Kafka"],
        "default_port": 9092,
        "field_schema": {},
        "capability_level": "managed",
    },
    {
        "platform_id": "elasticsearch",
        "name": "Elasticsearch",
        "category": "middleware",
        "protocols": ["HTTPS"],
        "default_port": 9200,
        "field_schema": {},
        "capability_level": "managed",
    },
    {
        "platform_id": "network_device",
        "name": "网络设备",
        "category": "network",
        "protocols": ["SNMP"],
        "default_port": 161,
        "field_schema": {},
        "capability_level": "managed",
    },
    {
        "platform_id": "firewall",
        "name": "防火墙",
        "category": "network",
        "protocols": ["SNMP", "SSH"],
        "default_port": 161,
        "field_schema": {},
        "capability_level": "managed",
    },
    {
        "platform_id": "load_balancer",
        "name": "负载均衡",
        "category": "network",
        "protocols": ["HTTPS"],
        "default_port": 443,
        "field_schema": {},
        "capability_level": "managed",
    },
    {
        "platform_id": "docker_host",
        "name": "Docker 主机",
        "category": "container",
        "protocols": ["SSH"],
        "default_port": 22,
        "field_schema": {},
        "capability_level": "managed",
    },
    {
        "platform_id": "cloud_account",
        "name": "云账号",
        "category": "cloud",
        "protocols": ["HTTPS"],
        "default_port": 443,
        "field_schema": {},
        "capability_level": "managed",
    },
)


class AssetCatalogError(ValueError):
    def __init__(self, detail: str, status_code: int = 422) -> None:
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code


def ensure_asset_catalog(session: Session) -> None:
    changed = False
    if session.get(AssetNode, DEFAULT_NODE_ID) is None:
        session.add(AssetNode(node_id=DEFAULT_NODE_ID, name=DEFAULT_NODE_NAME, parent_id=None, path=DEFAULT_NODE_NAME))
        changed = True
    for data in BUILTIN_PLATFORMS:
        if session.get(AssetPlatform, data["platform_id"]) is None:
            session.add(AssetPlatform(**data, builtin=True, enabled=True))
            changed = True
    if changed:
        session.commit()


def record_asset_audit(session: Session, event_type: str, payload: dict[str, Any]) -> None:
    record_audit(session, event_type, payload)


class AssetPlatformRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def list(self) -> list[AssetPlatform]:
        ensure_asset_catalog(self.session)
        return list(self.session.scalars(select(AssetPlatform).order_by(AssetPlatform.builtin.desc(), AssetPlatform.platform_id)))

    def get(self, platform_id: str) -> AssetPlatform | None:
        ensure_asset_catalog(self.session)
        return self.session.get(AssetPlatform, platform_id)

    def create(self, payload: AssetPlatformCreate) -> AssetPlatform:
        ensure_asset_catalog(self.session)
        try:
            _validate_platform_id(payload.platform_id)
            if self.session.get(AssetPlatform, payload.platform_id) is not None:
                raise AssetCatalogError("资产平台 ID 已存在", 409)
            if payload.capability_level != "inventory":
                raise AssetCatalogError("自定义资产平台只能仅纳管")
            values = payload.model_dump()
            values["capability_level"] = "inventory"
            platform = AssetPlatform(**values, builtin=False)
            self.session.add(platform)
            record_asset_audit(self.session, "asset_platform_created", {"platform_id": platform.platform_id})
            self.session.commit()
            self.session.refresh(platform)
            return platform
        except AssetCatalogError as exc:
            record_asset_audit(self.session, "asset_platform_create_rejected", {"platform_id": payload.platform_id, "reason": exc.detail})
            self.session.commit()
            raise

    def update(self, platform_id: str, payload: AssetPlatformUpdate) -> AssetPlatform:
        platform = self.get(platform_id)
        if platform is None:
            self._reject("asset_platform_update_rejected", {"platform_id": platform_id, "reason": "not_found"}, 404, "资产平台不存在")
        assert platform is not None
        values = payload.model_dump(exclude_unset=True)
        try:
            if not platform.builtin and values.get("capability_level", "inventory") != "inventory":
                raise AssetCatalogError("自定义资产平台只能仅纳管")
            if platform.builtin and "capability_level" in values and values["capability_level"] != platform.capability_level:
                raise AssetCatalogError("内置资产平台能力不可修改", 409)
            for field, value in values.items():
                setattr(platform, field, value)
            platform.updated_at = datetime.utcnow()
            record_asset_audit(self.session, "asset_platform_updated", {"platform_id": platform_id, "fields": sorted(values)})
            self.session.commit()
            self.session.refresh(platform)
            return platform
        except AssetCatalogError as exc:
            self._reject("asset_platform_update_rejected", {"platform_id": platform_id, "reason": exc.detail}, exc.status_code, exc.detail)
        raise AssertionError("unreachable")

    def delete(self, platform_id: str) -> None:
        platform = self.get(platform_id)
        if platform is None:
            self._reject("asset_platform_delete_rejected", {"platform_id": platform_id, "reason": "not_found"}, 404, "资产平台不存在")
        assert platform is not None
        if platform.builtin:
            self._reject("asset_platform_delete_rejected", {"platform_id": platform_id, "reason": "builtin"}, 409, "内置资产平台不可删除")
        if self.session.scalar(select(func.count()).select_from(Asset).where(Asset.platform_id == platform_id)):
            self._reject("asset_platform_delete_rejected", {"platform_id": platform_id, "reason": "assets"}, 409, "资产平台正在被资产使用")
        self.session.delete(platform)
        record_asset_audit(self.session, "asset_platform_deleted", {"platform_id": platform_id})
        self.session.commit()

    def _reject(self, event_type: str, payload: dict[str, Any], status_code: int, detail: str) -> None:
        record_asset_audit(self.session, event_type, payload)
        self.session.commit()
        raise AssetCatalogError(detail, status_code)


class AssetNodeRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def list(self) -> list[dict[str, object]]:
        ensure_asset_catalog(self.session)
        counts = dict(
            self.session.execute(select(Asset.node_id, func.count()).group_by(Asset.node_id)).all()
        )
        nodes = self.session.scalars(select(AssetNode).order_by(AssetNode.path, AssetNode.node_id))
        return [asset_node_to_dict(node, int(counts.get(node.node_id, 0))) for node in nodes]

    def get(self, node_id: str) -> AssetNode | None:
        ensure_asset_catalog(self.session)
        return self.session.get(AssetNode, node_id)

    def create(self, payload: AssetNodeCreate) -> AssetNode:
        ensure_asset_catalog(self.session)
        node_id = payload.node_id or self._next_node_id()
        try:
            _validate_node_id(node_id)
            if self.session.get(AssetNode, node_id) is not None:
                raise AssetCatalogError("资产节点 ID 已存在", 409)
            parent = self.session.get(AssetNode, payload.parent_id or DEFAULT_NODE_ID)
            if parent is None:
                raise AssetCatalogError("父节点不存在")
            self._assert_sibling_name_available(payload.name, parent.node_id)
            node = AssetNode(node_id=node_id, name=payload.name, parent_id=parent.node_id, path=f"{parent.path}/{payload.name}")
            self.session.add(node)
            record_asset_audit(self.session, "asset_node_created", {"node_id": node_id, "parent_id": parent.node_id})
            self.session.commit()
            self.session.refresh(node)
            return node
        except AssetCatalogError as exc:
            record_asset_audit(self.session, "asset_node_create_rejected", {"node_id": node_id, "reason": exc.detail})
            self.session.commit()
            raise

    def update(self, node_id: str, payload: AssetNodeUpdate) -> AssetNode:
        node = self.get(node_id)
        if node is None:
            self._reject("asset_node_update_rejected", {"node_id": node_id, "reason": "not_found"}, 404, "资产节点不存在")
        assert node is not None
        values = payload.model_dump(exclude_unset=True)
        try:
            if node_id == DEFAULT_NODE_ID and ("name" in values or "parent_id" in values):
                raise AssetCatalogError("默认组织节点不可修改", 409)
            parent_id = values.get("parent_id", node.parent_id)
            if parent_id is None:
                raise AssetCatalogError("资产节点必须有父节点")
            parent = self.session.get(AssetNode, parent_id)
            if parent is None:
                raise AssetCatalogError("父节点不存在")
            if parent.node_id == node_id or self._is_descendant(parent.node_id, node_id):
                raise AssetCatalogError("节点父级不能形成循环")
            name = values.get("name", node.name)
            self._assert_sibling_name_available(name, parent.node_id, excluded_node_id=node_id)
            node.name, node.parent_id = name, parent.node_id
            node.path = f"{parent.path}/{name}"
            node.updated_at = datetime.utcnow()
            self._refresh_descendant_paths(node)
            record_asset_audit(self.session, "asset_node_updated", {"node_id": node_id, "fields": sorted(values)})
            self.session.commit()
            self.session.refresh(node)
            return node
        except AssetCatalogError as exc:
            self._reject("asset_node_update_rejected", {"node_id": node_id, "reason": exc.detail}, exc.status_code, exc.detail)
        raise AssertionError("unreachable")

    def delete(self, node_id: str) -> None:
        node = self.get(node_id)
        if node is None:
            self._reject("asset_node_delete_rejected", {"node_id": node_id, "reason": "not_found"}, 404, "资产节点不存在")
        assert node is not None
        if node_id == DEFAULT_NODE_ID:
            self._reject("asset_node_delete_rejected", {"node_id": node_id, "reason": "default"}, 409, "默认组织节点不可删除")
        if self.session.scalar(select(func.count()).select_from(AssetNode).where(AssetNode.parent_id == node_id)):
            self._reject("asset_node_delete_rejected", {"node_id": node_id, "reason": "children"}, 409, "资产节点包含子节点")
        if self.session.scalar(select(func.count()).select_from(Asset).where(Asset.node_id == node_id)):
            self._reject("asset_node_delete_rejected", {"node_id": node_id, "reason": "assets"}, 409, "资产节点包含资产")
        self.session.delete(node)
        record_asset_audit(self.session, "asset_node_deleted", {"node_id": node_id})
        self.session.commit()

    def _next_node_id(self) -> str:
        count = int(self.session.scalar(select(func.count()).select_from(AssetNode)) or 0)
        return f"node_{count + 1:06d}"

    def _assert_sibling_name_available(self, name: str, parent_id: str | None, excluded_node_id: str | None = None) -> None:
        statement = select(AssetNode.node_id).where(AssetNode.parent_id == parent_id, AssetNode.name == name)
        if excluded_node_id:
            statement = statement.where(AssetNode.node_id != excluded_node_id)
        if self.session.scalar(statement) is not None:
            raise AssetCatalogError("同级节点名称已存在", 409)

    def _is_descendant(self, node_id: str, ancestor_id: str) -> bool:
        current = self.session.get(AssetNode, node_id)
        while current is not None and current.parent_id is not None:
            if current.parent_id == ancestor_id:
                return True
            current = self.session.get(AssetNode, current.parent_id)
        return False

    def _refresh_descendant_paths(self, node: AssetNode) -> None:
        children = list(self.session.scalars(select(AssetNode).where(AssetNode.parent_id == node.node_id)))
        for child in children:
            child.path = f"{node.path}/{child.name}"
            child.updated_at = datetime.utcnow()
            self._refresh_descendant_paths(child)

    def _reject(self, event_type: str, payload: dict[str, Any], status_code: int, detail: str) -> None:
        record_asset_audit(self.session, event_type, payload)
        self.session.commit()
        raise AssetCatalogError(detail, status_code)


def asset_platform_to_dict(platform: AssetPlatform) -> dict[str, object]:
    return {
        "platform_id": platform.platform_id,
        "name": platform.name,
        "category": platform.category,
        "protocols": platform.protocols or [],
        "default_port": platform.default_port,
        "field_schema": platform.field_schema or {},
        "capability_level": platform.capability_level,
        "builtin": platform.builtin,
        "enabled": platform.enabled,
        "created_at": _iso(platform.created_at),
        "updated_at": _iso(platform.updated_at),
    }


def asset_node_to_dict(node: AssetNode, asset_count: int) -> dict[str, object]:
    return {"node_id": node.node_id, "name": node.name, "parent_id": node.parent_id, "path": node.path, "asset_count": asset_count}


def asset_has_references(session: Session, asset_id: str, *, include_credential_bindings: bool = True) -> str | None:
    if session.scalar(
        select(func.count()).select_from(AssetDiscoveryJob).where(AssetDiscoveryJob.asset_id == asset_id)
    ) or session.scalar(
        select(func.count()).select_from(AssetEndpoint).where(AssetEndpoint.asset_id == asset_id)
    ):
        return "asset_discovery"
    if include_credential_bindings and session.scalar(
        select(func.count()).select_from(AssetCredentialBinding).where(AssetCredentialBinding.asset_id == asset_id)
    ):
        return "credential_binding"
    if include_credential_bindings and session.scalar(
        select(func.count()).select_from(Asset).where(Asset.asset_id == asset_id, Asset.credential_id.is_not(None))
    ):
        return "credential_binding"
    for job in session.scalars(select(CollectionJob)):
        if asset_id in (job.asset_ids or []):
            return "collection_job"
    for incident in session.scalars(select(Incident)):
        if asset_id in (incident.asset_ids or []):
            return "incident"
    approvals = list(session.scalars(select(ApprovalRequest)))
    for approval in approvals:
        params = approval.params or {}
        if asset_id in {str(params.get("asset_id") or ""), str(params.get("target_asset_id") or "")}:
            return "approval_execution"
    if session.scalar(select(func.count()).select_from(LogEvent).where(LogEvent.asset_id == asset_id)):
        return "log_event"
    return None


def _validate_platform_id(platform_id: str) -> None:
    if not PLATFORM_ID_PATTERN.fullmatch(platform_id):
        raise AssetCatalogError("资产平台 ID 只能包含小写字母、数字和下划线")


def _validate_node_id(node_id: str) -> None:
    if not PLATFORM_ID_PATTERN.fullmatch(node_id):
        raise AssetCatalogError("资产节点 ID 只能包含小写字母、数字和下划线")


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None
