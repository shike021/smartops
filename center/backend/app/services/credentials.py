from __future__ import annotations

import json
from datetime import datetime
from uuid import uuid4

from sqlalchemy import func, select, union
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from aiops_common.secret_envelope import open_secret, seal_secret

from center.backend.app.models import Asset, AssetCredentialBinding, AssetPlatform, Credential
from center.backend.app.schemas import AssetCredentialBindingCreate, CredentialCreate, CredentialUpdate, validate_credential_secret
from center.backend.app.services.audit import record_audit


class CredentialServiceError(Exception):
    def __init__(self, detail: str, status_code: int = 409) -> None:
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code


def credential_supports_protocol(credential: Credential, protocol: str) -> bool:
    if protocol == "ssh":
        return credential.auth_type in {"password", "private_key"}
    return True


class CredentialRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def list(self) -> list[Credential]:
        return list(self.session.scalars(select(Credential).order_by(Credential.credential_id)))

    def get(self, credential_id: str) -> Credential | None:
        return self.session.get(Credential, credential_id)

    def create(self, payload: CredentialCreate) -> Credential:
        secret = {"password": payload.secret_ref} if payload.secret_ref is not None and payload.auth_type == "password" else (
            {"private_key": payload.secret_ref} if payload.secret_ref is not None else payload.secret
        )
        assert secret is not None
        credential = Credential(
            credential_id=f"cred_{uuid4().hex}",
            name=payload.name,
            username=payload.username,
            auth_type=payload.auth_type,
            encrypted_secret=encrypt_credential_secret(payload.auth_type, secret),
            is_active=True,
        )
        self.session.add(credential)
        self._audit("credential_created", {"credential_id": credential.credential_id, "auth_type": payload.auth_type})
        self.session.commit()
        self.session.refresh(credential)
        return credential

    def update(self, credential_id: str, payload: CredentialUpdate) -> Credential:
        credential = self.get(credential_id)
        if credential is None:
            raise CredentialServiceError("凭据不存在", 404)
        values = payload.model_dump(exclude_unset=True)
        if "name" in values:
            credential.name = values["name"]
        if "username" in values:
            credential.username = values["username"]
        if "is_active" in values:
            credential.is_active = values["is_active"]
        secret_upgraded = False
        if payload.secret is not None:
            validate_credential_secret(credential.auth_type, payload.secret)
            credential.encrypted_secret = encrypt_credential_secret(credential.auth_type, payload.secret)
        else:
            current_secret = open_credential_secret(credential)
            if current_secret.get("version") == 1:
                credential.encrypted_secret = encrypt_credential_secret(
                    credential.auth_type,
                    current_secret["secret"],
                )
                secret_upgraded = True
        self._audit(
            "credential_updated",
            {
                "credential_id": credential_id,
                "fields": sorted(field for field in values if field != "secret"),
                "secret_rotated": payload.secret is not None,
                "secret_upgraded": secret_upgraded,
                "is_active": credential.is_active,
            },
        )
        self.session.commit()
        self.session.refresh(credential)
        return credential

    def delete(self, credential_id: str) -> None:
        credential = self.get(credential_id)
        if credential is None:
            raise CredentialServiceError("凭据不存在", 404)
        if self.binding_count(credential_id):
            self._audit("credential_delete_rejected", {"credential_id": credential_id, "reason": "bound"})
            self.session.commit()
            raise CredentialServiceError("凭据已绑定资产，无法删除")
        self.session.delete(credential)
        self._audit("credential_deleted", {"credential_id": credential_id})
        self.session.commit()

    def binding_count(self, credential_id: str) -> int:
        referenced_assets = union(
            select(AssetCredentialBinding.asset_id).where(AssetCredentialBinding.credential_id == credential_id),
            select(Asset.asset_id).where(Asset.credential_id == credential_id),
        ).subquery()
        return int(
            self.session.scalar(select(func.count()).select_from(referenced_assets)) or 0
        )

    def _audit(self, event_type: str, payload: dict[str, object]) -> None:
        record_audit(self.session, event_type, payload)


class AssetCredentialBindingRepository:
    def __init__(self, session: Session) -> None:
        self.session = session
        self.credentials = CredentialRepository(session)

    def list(self, asset_id: str) -> list[AssetCredentialBinding]:
        self._asset_or_error(asset_id)
        return list(self.session.scalars(select(AssetCredentialBinding).where(AssetCredentialBinding.asset_id == asset_id).order_by(AssetCredentialBinding.created_at, AssetCredentialBinding.binding_id)))

    def create(self, asset_id: str, payload: AssetCredentialBindingCreate) -> AssetCredentialBinding:
        binding = self.create_in_transaction(asset_id, payload)
        try:
            self.session.commit()
        except IntegrityError as exc:
            self.session.rollback()
            raise CredentialServiceError("该资产协议已经存在默认凭据") from exc
        self.session.refresh(binding)
        return binding

    def create_in_transaction(self, asset_id: str, payload: AssetCredentialBindingCreate) -> AssetCredentialBinding:
        asset = self._asset_or_error(asset_id)
        credential = self.credentials.get(payload.credential_id)
        if credential is None:
            raise CredentialServiceError("凭据不存在", 404)
        if not credential.is_active:
            raise CredentialServiceError("已停用的凭据不能绑定资产")
        self._validate_protocol(asset, credential, payload.protocol)
        if payload.is_default and self._default_binding(asset_id, payload.protocol) is not None:
            raise CredentialServiceError("该资产协议已经存在默认凭据")
        binding = AssetCredentialBinding(
            binding_id=f"binding_{uuid4().hex}",
            asset_id=asset_id,
            credential_id=credential.credential_id,
            protocol=payload.protocol,
            purpose=payload.purpose,
            username_override=payload.username_override,
            is_default=payload.is_default,
        )
        self.session.add(binding)
        if binding.is_default and binding.protocol == "ssh":
            asset.credential_id = binding.credential_id
        self._audit(
            "asset_credential_bound",
            {"asset_id": asset_id, "binding_id": binding.binding_id, "credential_id": credential.credential_id, "protocol": binding.protocol, "is_default": binding.is_default},
        )
        return binding

    def ensure_default_ssh_binding_in_transaction(self, asset_id: str, credential_id: str) -> AssetCredentialBinding:
        asset = self._asset_or_error(asset_id)
        credential = self.credentials.get(credential_id)
        if credential is None:
            raise CredentialServiceError("凭据不存在", 404)
        if not credential.is_active:
            raise CredentialServiceError("已停用的凭据不能绑定资产")
        self._validate_protocol(asset, credential, "ssh")
        binding = self.session.scalar(
            select(AssetCredentialBinding).where(
                AssetCredentialBinding.asset_id == asset_id,
                AssetCredentialBinding.credential_id == credential_id,
                AssetCredentialBinding.protocol == "ssh",
                AssetCredentialBinding.purpose == "default",
            )
        )
        current_default = self._default_binding(asset_id, "ssh")
        if current_default is not None and current_default.binding_id != (binding.binding_id if binding else None):
            current_default.is_default = False
            self.session.flush()
        if binding is None:
            binding = self.create_in_transaction(
                asset_id,
                AssetCredentialBindingCreate(credential_id=credential_id, protocol="ssh", purpose="default", is_default=True),
            )
        else:
            binding.is_default = True
        asset.credential_id = credential_id
        return binding

    def clear_default_ssh_binding_in_transaction(self, asset_id: str) -> None:
        asset = self._asset_or_error(asset_id)
        current_default = self._default_binding(asset_id, "ssh")
        if current_default is not None:
            current_default.is_default = False
        asset.credential_id = None
        self._audit(
            "asset_credential_default_cleared",
            {
                "asset_id": asset_id,
                "binding_id": current_default.binding_id if current_default else None,
                "protocol": "ssh",
            },
        )

    def delete(self, asset_id: str, binding_id: str) -> None:
        asset = self._asset_or_error(asset_id)
        binding = self.session.get(AssetCredentialBinding, binding_id)
        if binding is None or binding.asset_id != asset_id:
            raise CredentialServiceError("凭据绑定不存在", 404)
        was_default_ssh = binding.is_default and binding.protocol == "ssh"
        self.session.delete(binding)
        self.session.flush()
        replacement: AssetCredentialBinding | None = None
        if was_default_ssh:
            replacement = self.session.scalar(
                select(AssetCredentialBinding)
                .join(Credential, Credential.credential_id == AssetCredentialBinding.credential_id)
                .where(
                    AssetCredentialBinding.asset_id == asset_id,
                    AssetCredentialBinding.protocol == "ssh",
                    Credential.is_active.is_(True),
                )
                .order_by(AssetCredentialBinding.created_at, AssetCredentialBinding.binding_id)
            )
            if replacement is not None:
                replacement.is_default = True
                asset.credential_id = replacement.credential_id
            else:
                asset.credential_id = None
        self._audit(
            "asset_credential_unbound",
            {"asset_id": asset_id, "binding_id": binding_id, "protocol": binding.protocol, "replacement_binding_id": replacement.binding_id if replacement else None},
        )
        self.session.commit()

    def promote_default(self, asset_id: str, binding_id: str) -> AssetCredentialBinding:
        asset = self._asset_or_error(asset_id)
        binding = self.get(asset_id, binding_id)
        if binding is None:
            raise CredentialServiceError("凭据绑定不存在", 404)
        credential = self.credentials.get(binding.credential_id)
        if credential is None or not credential.is_active:
            raise CredentialServiceError("凭据不存在或已停用")
        self._validate_protocol(asset, credential, binding.protocol)
        current_default = self._default_binding(asset_id, binding.protocol)
        if current_default is not None and current_default.binding_id != binding.binding_id:
            current_default.is_default = False
            self.session.flush()
        binding.is_default = True
        if binding.protocol == "ssh":
            asset.credential_id = binding.credential_id
        self._audit(
            "asset_credential_default_changed",
            {
                "asset_id": asset_id,
                "binding_id": binding.binding_id,
                "protocol": binding.protocol,
                "previous_binding_id": current_default.binding_id if current_default and current_default.binding_id != binding.binding_id else None,
            },
        )
        try:
            self.session.commit()
        except IntegrityError as exc:
            self.session.rollback()
            raise CredentialServiceError("该资产协议已经存在默认凭据") from exc
        self.session.refresh(binding)
        return binding

    def get(self, asset_id: str, binding_id: str) -> AssetCredentialBinding | None:
        binding = self.session.get(AssetCredentialBinding, binding_id)
        return binding if binding is not None and binding.asset_id == asset_id else None

    def _asset_or_error(self, asset_id: str) -> Asset:
        asset = self.session.get(Asset, asset_id)
        if asset is None:
            raise CredentialServiceError("资产不存在", 404)
        return asset

    def _default_binding(self, asset_id: str, protocol: str) -> AssetCredentialBinding | None:
        return self.session.scalar(
            select(AssetCredentialBinding).where(
                AssetCredentialBinding.asset_id == asset_id,
                AssetCredentialBinding.protocol == protocol,
                AssetCredentialBinding.is_default.is_(True),
            )
        )

    def _validate_protocol(self, asset: Asset, credential: Credential, protocol: str) -> None:
        if not credential_supports_protocol(credential, protocol):
            raise CredentialServiceError("SSH 仅支持 password 或 private_key 凭据", 422)
        platform = self.session.get(AssetPlatform, asset.platform_id) if asset.platform_id else None
        if platform is not None and protocol not in {item.lower() for item in (platform.protocols or [])}:
            raise CredentialServiceError("资产平台不支持该协议", 422)

    def _audit(self, event_type: str, payload: dict[str, object]) -> None:
        record_audit(self.session, event_type, payload)


def credential_to_dict(credential: Credential, *, binding_count: int = 0) -> dict[str, object]:
    return {
        "credential_id": credential.credential_id,
        "name": credential.name,
        "username": credential.username,
        "auth_type": credential.auth_type,
        "is_active": credential.is_active,
        "is_configured": bool(credential.encrypted_secret),
        "secret_mask": "********" if credential.encrypted_secret else "",
        "created_at": _iso(credential.created_at),
        "updated_at": _iso(credential.updated_at),
        "binding_count": binding_count,
    }


def binding_to_dict(binding: AssetCredentialBinding) -> dict[str, object]:
    return {
        "binding_id": binding.binding_id,
        "asset_id": binding.asset_id,
        "credential_id": binding.credential_id,
        "protocol": binding.protocol,
        "purpose": binding.purpose,
        "username_override": binding.username_override,
        "is_default": binding.is_default,
        "created_at": _iso(binding.created_at),
        "updated_at": _iso(binding.updated_at),
    }


def encrypt_credential_secret(credential_type: str, secret: dict[str, str]) -> str:
    plaintext = json.dumps(
        {"version": 2, "credential_type": credential_type, "secret": secret},
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    )
    return seal_secret(plaintext)


def open_credential_secret(credential: Credential) -> dict[str, object]:
    plaintext = open_secret(credential.encrypted_secret)
    try:
        value = json.loads(plaintext)
    except json.JSONDecodeError:
        value = plaintext
    if isinstance(value, dict) and value.get("version") == 2 and value.get("credential_type") == credential.auth_type and isinstance(value.get("secret"), dict):
        return value
    if credential.auth_type in {"password", "private_key"} and isinstance(value, str):
        field = "password" if credential.auth_type == "password" else "private_key"
        return {"version": 1, "credential_type": credential.auth_type, "secret": {field: value}}
    raise ValueError("credential secret has an unsupported format")


def decrypt_secret_ref(encrypted_secret: str) -> str:
    """Compatibility helper for callers which still need legacy scalar plaintext."""
    return open_secret(encrypted_secret)


def encrypt_secret_ref(secret_ref: str) -> str:
    """Compatibility helper for non-credential encrypted scalar fields."""
    return seal_secret(secret_ref)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None
