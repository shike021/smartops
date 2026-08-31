from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from uuid import uuid4

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from center.backend.app.models import Asset, AssetCredentialBinding, AssetDiscoveryJob, AssetNode, AssetPlatform, Credential
from center.backend.app.schemas import AssetBatchCreate
from center.backend.app.services.asset_catalog import DEFAULT_NODE_ID, ensure_asset_catalog
from center.backend.app.services.audit import record_audit
from center.backend.app.services.credentials import encrypt_credential_secret


class AssetBatchError(Exception):
    def __init__(self, detail: str, status_code: int = 422) -> None:
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code


@dataclass(frozen=True)
class AssetBatchResult:
    batch_id: str
    asset_ids: list[str]
    discovery_job_ids: list[str]


class AssetBatchRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def create(self, payload: AssetBatchCreate, max_assets: int | None) -> AssetBatchResult:
        ensure_asset_catalog(self.session)
        _lock_asset_quota(self.session)
        rows = [
            {
                "row_number": index,
                "hostname": item.hostname.strip(),
                "ip": item.ip.strip(),
                "login_port": item.login_port,
                "username": item.username.strip() if item.username else None,
                "password": item.password.get_secret_value() if item.password else None,
                "credential_id": item.credential_id.strip() if item.credential_id else None,
                "platform_id": item.platform_id.strip() if item.platform_id else None,
                "node_id": item.node_id.strip() if item.node_id else DEFAULT_NODE_ID,
                "tags": list(item.tags),
            }
            for index, item in enumerate(payload.items, start=1)
        ]
        self._validate(rows, max_assets)

        batch_id = f"batch_{uuid4().hex}"
        asset_ids: list[str] = []
        discovery_job_ids: list[str] = []
        try:
            for row in rows:
                asset_id = f"asset_{uuid4().hex}"
                credential_id = str(row["credential_id"] or f"cred_{uuid4().hex}")
                binding_id = f"binding_{uuid4().hex}"
                discovery_job_id = f"adis_{uuid4().hex}"
                credential = self.session.get(Credential, credential_id)
                created_credential: Credential | None = None
                if credential is None:
                    created_credential = Credential(
                        credential_id=credential_id,
                        name=f"{row['hostname']} 登录凭据",
                        username=str(row["username"]),
                        auth_type="password",
                        encrypted_secret=encrypt_credential_secret("password", {"password": str(row["password"])}),
                        is_active=True,
                    )
                platform_id = str(row["platform_id"] or "unknown")
                asset = Asset(
                    asset_id=asset_id,
                    hostname=row["hostname"],
                    ip=row["ip"],
                    ssh_port=row["login_port"],
                    asset_type=platform_id,
                    platform_id=str(row["platform_id"]) if row["platform_id"] else None,
                    node_id=str(row["node_id"]),
                    os_type="unknown",
                    credential_id=None,
                    tags=list(row["tags"]),
                    health_status="unknown",
                )
                binding = AssetCredentialBinding(
                    binding_id=binding_id,
                    asset_id=asset_id,
                    credential_id=credential_id,
                    protocol="discovery",
                    purpose="discovery",
                    is_default=False,
                )
                discovery_job = AssetDiscoveryJob(
                    job_id=discovery_job_id,
                    batch_id=batch_id,
                    asset_id=asset_id,
                    credential_id=credential_id,
                    binding_id=binding_id,
                    requested_port=row["login_port"],
                    status="queued",
                    attempts=0,
                    max_attempts=2,
                    attempt_summary=[],
                )
                if created_credential is not None:
                    self.session.add(created_credential)
                self.session.add_all([asset, binding, discovery_job])
                asset_ids.append(asset_id)
                discovery_job_ids.append(discovery_job_id)
            record_audit(
                self.session,
                "asset_batch_created",
                {
                    "batch_id": batch_id,
                    "asset_ids": asset_ids,
                    "discovery_job_ids": discovery_job_ids,
                    "created": len(asset_ids),
                },
                action="asset.batch_create",
                object_type="asset_batch",
                result="success",
                risk_level="medium",
                summary=f"批量录入 {len(asset_ids)} 台资产",
            )
            self.session.commit()
            return AssetBatchResult(
                batch_id=batch_id,
                asset_ids=asset_ids,
                discovery_job_ids=discovery_job_ids,
            )
        except Exception:
            self.session.rollback()
            raise

    def _validate(self, rows: list[dict[str, object]], max_assets: int | None) -> None:
        seen_names: set[str] = set()
        seen_ips: set[str] = set()
        for row in rows:
            row_number = int(row["row_number"])
            hostname = str(row["hostname"])
            address = str(row["ip"])
            username = str(row["username"] or "")
            password = str(row["password"] or "")
            credential_id = str(row["credential_id"] or "")
            platform_id = str(row["platform_id"] or "")
            node_id = str(row["node_id"] or "")
            login_port = int(row["login_port"])
            if not hostname:
                raise AssetBatchError(f"第 {row_number} 行：资产名称不能为空")
            if not credential_id and not username:
                raise AssetBatchError(f"第 {row_number} 行：登录账号不能为空")
            if not credential_id and not password:
                raise AssetBatchError(f"第 {row_number} 行：登录密码不能为空")
            if credential_id:
                credential = self.session.get(Credential, credential_id)
                if credential is None or not credential.is_active:
                    raise AssetBatchError(f"第 {row_number} 行：已有凭据不存在或已停用")
                if credential.auth_type != "password":
                    raise AssetBatchError(f"第 {row_number} 行：自动登录探测当前仅支持密码凭据")
            if platform_id:
                platform = self.session.get(AssetPlatform, platform_id)
                if platform is None or not platform.enabled:
                    raise AssetBatchError(f"第 {row_number} 行：资产平台不存在或已停用")
            if not node_id or self.session.get(AssetNode, node_id) is None:
                raise AssetBatchError(f"第 {row_number} 行：归属节点不存在")
            if not 1 <= login_port <= 65535:
                raise AssetBatchError(f"第 {row_number} 行：登录端口必须在 1 到 65535 之间")
            try:
                ipaddress.ip_address(address)
            except ValueError as exc:
                raise AssetBatchError(f"第 {row_number} 行：IP 地址无效") from exc
            if hostname in seen_names:
                raise AssetBatchError(f"第 {row_number} 行：资产名称重复")
            if address in seen_ips:
                raise AssetBatchError(f"第 {row_number} 行：IP 地址重复")
            seen_names.add(hostname)
            seen_ips.add(address)

        existing_name = self.session.scalar(select(Asset.hostname).where(Asset.hostname.in_(seen_names)).limit(1))
        if existing_name is not None:
            raise AssetBatchError(f"资产名称已存在：{existing_name}")
        existing_ip = self.session.scalar(select(Asset.ip).where(Asset.ip.in_(seen_ips)).limit(1))
        if existing_ip is not None:
            raise AssetBatchError(f"IP 地址已存在：{existing_ip}")
        current_count = int(self.session.scalar(select(func.count()).select_from(Asset)) or 0)
        if max_assets is not None and current_count + len(rows) > max_assets:
            raise AssetBatchError("许可证资产额度不足", 403)


def _lock_asset_quota(session: Session) -> None:
    if session.get_bind().dialect.name == "postgresql":
        session.execute(text("SELECT pg_advisory_xact_lock(:lock_id)"), {"lock_id": 7_243_691_337_246_801_921})
