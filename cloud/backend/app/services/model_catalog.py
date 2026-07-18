from __future__ import annotations

import base64
import binascii
import os
import re
import uuid
from datetime import datetime
from time import perf_counter
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from cloud.backend.app.models import AIModel, AIProvider, CloudAuditLog, License, LicenseAIModel
from cloud.backend.app.schemas import (
    AIModelCreate,
    AIModelUpdate,
    AIProviderCreate,
    AIProviderUpdate,
    LicenseAIModelsUpdate,
)
from cloud.backend.app.services.ai_gateway import CloudAIProviderError, CloudAITransport, OpenAICompatibleCloudAIConfig, OpenAICompatibleCloudAIProvider


class ModelCatalogError(Exception):
    def __init__(
        self,
        detail: str,
        status_code: int = 400,
        *,
        provider_id: str | None = None,
        model_id: str | None = None,
        status_category: str | None = None,
    ) -> None:
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code
        self.provider_id = provider_id
        self.model_id = model_id
        self.status_category = status_category


def cloud_encryption_key() -> bytes:
    value = os.getenv("SMARTOPS_CLOUD_ENCRYPTION_KEY", "")
    if not value:
        raise ModelCatalogError("SMARTOPS_CLOUD_ENCRYPTION_KEY 未配置或无效")
    try:
        key = _b64url_decode(value)
    except (UnicodeEncodeError, binascii.Error, ValueError) as exc:
        raise ModelCatalogError("SMARTOPS_CLOUD_ENCRYPTION_KEY 未配置或无效") from exc
    if len(key) != 32:
        raise ModelCatalogError("SMARTOPS_CLOUD_ENCRYPTION_KEY 未配置或无效")
    return key


def encrypt_api_key(value: str) -> str:
    if not value:
        raise ModelCatalogError("供应商 API Key 不能为空")
    nonce = os.urandom(12)
    ciphertext = AESGCM(cloud_encryption_key()).encrypt(nonce, value.encode("utf-8"), None)
    return base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")


def decrypt_api_key(value: str) -> str:
    try:
        envelope = _b64url_decode(value)
        plaintext = AESGCM(cloud_encryption_key()).decrypt(envelope[:12], envelope[12:], None)
        return plaintext.decode("utf-8")
    except (UnicodeEncodeError, binascii.Error, InvalidTag, ValueError, UnicodeDecodeError) as exc:
        raise ModelCatalogError("SMARTOPS_CLOUD_ENCRYPTION_KEY 未配置或无法解密供应商 Key", status_code=503) from exc


def _b64url_decode(value: str) -> bytes:
    if not re.fullmatch(r"[A-Za-z0-9_-]*={0,2}", value):
        raise ValueError("value is not URL-safe Base64")
    return base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)


def normalize_provider_endpoint(value: str) -> str:
    try:
        parsed = urlsplit(value.strip())
        _ = parsed.port
    except ValueError as exc:
        raise ModelCatalogError("供应商地址必须是有效的 HTTP(S) 基础地址") from exc
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise ModelCatalogError("供应商地址必须是有效的 HTTP(S) 基础地址")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ModelCatalogError("供应商地址不能包含凭据、查询参数或片段")
    path = parsed.path.rstrip("/")
    if path.endswith("/chat/completions"):
        path = path[: -len("/chat/completions")]
    return urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), path, "", ""))


class ModelCatalog:
    def __init__(self, session: Session) -> None:
        self.session = session

    def create_provider(self, payload: AIProviderCreate) -> AIProvider:
        provider = AIProvider(
            provider_id=f"provider_{uuid.uuid4().hex}",
            name=payload.name.strip(),
            endpoint=normalize_provider_endpoint(payload.endpoint),
            encrypted_api_key=encrypt_api_key(payload.api_key),
            enabled=payload.enabled,
            created_at=datetime.utcnow(),
            updated_at=datetime.utcnow(),
        )
        self.session.add(provider)
        try:
            self.session.commit()
        except IntegrityError as exc:
            self.session.rollback()
            raise ModelCatalogError("AI 供应商名称已存在", status_code=409) from exc
        self.session.refresh(provider)
        return provider

    def list_providers(self) -> list[AIProvider]:
        return list(self.session.scalars(select(AIProvider).order_by(AIProvider.created_at, AIProvider.provider_id)))

    def get_provider(self, provider_id: str) -> AIProvider:
        provider = self.session.get(AIProvider, provider_id)
        if provider is None:
            raise ModelCatalogError("AI 供应商不存在", status_code=404)
        return provider

    def update_provider(self, provider_id: str, payload: AIProviderUpdate) -> AIProvider:
        provider = self.get_provider(provider_id)
        fields = payload.model_fields_set
        final_enabled = payload.enabled if "enabled" in fields else provider.enabled
        if "api_key" in fields and not payload.api_key and final_enabled:
            raise ModelCatalogError("启用中的供应商不能清除 API Key")
        if final_enabled and not provider.encrypted_api_key and "api_key" not in fields:
            raise ModelCatalogError("启用中的供应商必须配置 API Key")
        if "enabled" in fields and not payload.enabled and self._provider_is_referenced(provider_id):
            raise ModelCatalogError("供应商仍被默认模型或许可证授权引用，不能停用", status_code=409)
        if "name" in fields and payload.name is not None:
            provider.name = payload.name.strip()
        if "endpoint" in fields and payload.endpoint is not None:
            provider.endpoint = normalize_provider_endpoint(payload.endpoint)
        if "api_key" in fields:
            provider.encrypted_api_key = encrypt_api_key(payload.api_key) if payload.api_key else ""
        if "enabled" in fields and payload.enabled is not None:
            provider.enabled = payload.enabled
        provider.updated_at = datetime.utcnow()
        self._audit("ai_provider_updated", {"provider_id": provider_id, "key_rotated": "api_key" in fields and bool(payload.api_key)})
        self.session.commit()
        self.session.refresh(provider)
        return provider

    def delete_provider(self, provider_id: str) -> None:
        provider = self.get_provider(provider_id)
        if self.session.scalar(select(AIModel.model_id).where(AIModel.provider_id == provider_id).limit(1)):
            raise ModelCatalogError("供应商仍有关联模型，不能删除", status_code=409)
        self.session.delete(provider)
        self._audit("ai_provider_deleted", {"provider_id": provider_id})
        self.session.commit()

    def create_model(self, payload: AIModelCreate) -> AIModel:
        provider = self.get_provider(payload.provider_id)
        if not provider.enabled:
            raise ModelCatalogError("供应商已停用，不能创建模型", status_code=409)
        model = AIModel(
            model_id=f"model_{uuid.uuid4().hex}",
            provider_id=provider.provider_id,
            upstream_model_id=payload.upstream_model_id.strip(),
            display_name=payload.display_name.strip(),
            capabilities=list(payload.capabilities),
            enabled=payload.enabled,
            created_at=datetime.utcnow(),
            updated_at=datetime.utcnow(),
        )
        self.session.add(model)
        self._audit("ai_model_created", {"provider_id": provider.provider_id, "model_id": model.model_id})
        try:
            self.session.commit()
        except IntegrityError as exc:
            self.session.rollback()
            raise ModelCatalogError("同一供应商下的上游模型 ID 已存在", status_code=409) from exc
        self.session.refresh(model)
        return model

    def list_models(self) -> list[AIModel]:
        return list(self.session.scalars(select(AIModel).order_by(AIModel.created_at, AIModel.model_id)))

    def get_model(self, model_id: str) -> AIModel:
        model = self.session.get(AIModel, model_id)
        if model is None:
            raise ModelCatalogError("AI 模型不存在", status_code=404)
        return model

    def update_model(self, model_id: str, payload: AIModelUpdate) -> AIModel:
        model = self.get_model(model_id)
        fields = payload.model_fields_set
        if "enabled" in fields and not payload.enabled and self._model_is_referenced(model_id):
            raise ModelCatalogError("模型仍被默认设置或许可证授权引用，不能停用", status_code=409)
        if "is_global_default" in fields and payload.is_global_default:
            self._validate_default_model(model)
            for item in self.session.scalars(select(AIModel).where(AIModel.is_global_default.is_(True))):
                item.is_global_default = False
            model.is_global_default = True
        elif "is_global_default" in fields:
            model.is_global_default = False
        if "display_name" in fields and payload.display_name is not None:
            model.display_name = payload.display_name.strip()
        if "capabilities" in fields and payload.capabilities is not None:
            model.capabilities = list(payload.capabilities)
        if "enabled" in fields and payload.enabled is not None:
            model.enabled = payload.enabled
        model.updated_at = datetime.utcnow()
        self._audit("ai_model_updated", {"model_id": model_id})
        self.session.commit()
        self.session.refresh(model)
        return model

    def delete_model(self, model_id: str) -> None:
        model = self.get_model(model_id)
        if self._model_is_referenced(model_id):
            raise ModelCatalogError("模型仍被默认设置或许可证授权引用，不能删除", status_code=409)
        self.session.delete(model)
        self._audit("ai_model_deleted", {"model_id": model_id})
        self.session.commit()

    def test_provider(self, provider_id: str, model_id: str | None, transport: CloudAITransport) -> tuple[AIProvider, AIModel]:
        provider = self.get_provider(provider_id)
        if not provider.enabled:
            raise ModelCatalogError("供应商已停用，不能测试", status_code=409)
        model = self.get_model(model_id) if model_id else self.session.scalar(
            select(AIModel).where(AIModel.provider_id == provider_id, AIModel.enabled.is_(True)).order_by(AIModel.created_at)
        )
        if model is None or model.provider_id != provider_id or not model.enabled:
            raise ModelCatalogError("供应商没有可测试的启用模型", status_code=409)
        started = perf_counter()
        try:
            key = decrypt_api_key(provider.encrypted_api_key)
            OpenAICompatibleCloudAIProvider(
                OpenAICompatibleCloudAIConfig(endpoint=provider.endpoint, api_key=key, model=model.upstream_model_id), transport=transport
            ).analyze({"provider_test": True})
        except CloudAIProviderError:
            self._record_test_result(provider, model, "failed", started, "provider_request_failed")
            raise ModelCatalogError("供应商连通性测试失败", status_code=502)
        self._record_test_result(provider, model, "healthy", started, None)
        return provider, model

    def replace_license_models(self, license_id: str, payload: LicenseAIModelsUpdate) -> list[LicenseAIModel]:
        if self.session.get(License, license_id) is None:
            raise ModelCatalogError("许可证不存在", status_code=404)
        ids = list(dict.fromkeys(payload.model_ids))
        if len(ids) != len(payload.model_ids) or payload.default_model_id not in ids:
            raise ModelCatalogError("允许模型和默认模型配置无效")
        models = list(self.session.scalars(select(AIModel).where(AIModel.model_id.in_(ids))))
        if len(models) != len(ids):
            raise ModelCatalogError("允许模型包含不存在的模型")
        default = next(model for model in models if model.model_id == payload.default_model_id)
        self._validate_default_model(default)
        for model in models:
            if model.model_id != default.model_id:
                self._validate_license_model(model)
        self.session.query(LicenseAIModel).filter(LicenseAIModel.license_id == license_id).delete(synchronize_session=False)
        associations = [
            LicenseAIModel(license_id=license_id, model_id=model_id, is_default=model_id == payload.default_model_id, created_at=datetime.utcnow())
            for model_id in ids
        ]
        self.session.add_all(associations)
        self._audit("license_ai_models_updated", {"license_id": license_id, "model_ids": ids, "default_model_id": payload.default_model_id})
        self.session.commit()
        return associations

    def list_license_models(self, license_id: str) -> list[tuple[LicenseAIModel, AIModel]]:
        if self.session.get(License, license_id) is None:
            raise ModelCatalogError("许可证不存在", status_code=404)
        return list(
            self.session.execute(
                select(LicenseAIModel, AIModel)
                .join(AIModel, AIModel.model_id == LicenseAIModel.model_id)
                .where(LicenseAIModel.license_id == license_id)
                .order_by(LicenseAIModel.is_default.desc(), AIModel.display_name, AIModel.model_id)
            )
        )

    def import_legacy_environment_if_empty(self, transport: CloudAITransport) -> AIModel | None:
        if self.session.scalar(select(AIProvider.provider_id).limit(1)):
            return None
        endpoint = os.getenv("SMARTOPS_CLOUD_AI_ENDPOINT", "").strip()
        api_key = os.getenv("SMARTOPS_CLOUD_AI_API_KEY", "").strip()
        upstream_model_id = os.getenv("SMARTOPS_CLOUD_AI_MODEL", "").strip()
        legacy_values = (endpoint, api_key, upstream_model_id)
        if not any(legacy_values):
            return None
        if not all(legacy_values):
            raise ModelCatalogError("旧版云端 AI 环境变量不完整", status_code=503)
        cloud_encryption_key()
        provider = AIProvider(
            provider_id=f"provider_{uuid.uuid4().hex}",
            name="默认供应商",
            endpoint=normalize_provider_endpoint(endpoint),
            encrypted_api_key=encrypt_api_key(api_key),
            enabled=True,
            created_at=datetime.utcnow(),
            updated_at=datetime.utcnow(),
        )
        model = AIModel(
            model_id=f"model_{uuid.uuid4().hex}",
            provider_id=provider.provider_id,
            upstream_model_id=upstream_model_id,
            display_name="托管模型",
            capabilities=["analysis"],
            enabled=True,
            created_at=datetime.utcnow(),
            updated_at=datetime.utcnow(),
        )
        self.session.add_all([provider, model])
        self.session.commit()
        try:
            self.test_provider(provider.provider_id, model.model_id, transport)
        except ModelCatalogError:
            self._audit(
                "legacy_ai_environment_imported",
                {
                    "provider_id": provider.provider_id,
                    "model_id": model.model_id,
                    "result": "failed",
                    "status_category": "provider_request_failed",
                },
            )
            self.session.commit()
            self.session.refresh(model)
            return model

        model.is_global_default = True
        for license_record in self.session.scalars(select(License)):
            self.session.add(
                LicenseAIModel(
                    license_id=license_record.license_id,
                    model_id=model.model_id,
                    is_default=True,
                    created_at=datetime.utcnow(),
                )
            )
        self._audit(
            "legacy_ai_environment_imported",
            {
                "provider_id": provider.provider_id,
                "model_id": model.model_id,
                "result": "success",
                "status_category": "healthy",
            },
        )
        self.session.commit()
        self.session.refresh(model)
        return model

    def provider_for_license(self, license_id: str, transport: CloudAITransport) -> tuple[OpenAICompatibleCloudAIProvider, dict[str, str]]:
        if not self.session.scalar(select(AIProvider.provider_id).limit(1)):
            raise ModelCatalogError("SmartOps 托管 AI 尚未配置真实模型服务", status_code=503, status_category="routing_unconfigured")
        association = self.session.scalar(
            select(LicenseAIModel)
            .where(LicenseAIModel.license_id == license_id, LicenseAIModel.is_default.is_(True))
            .limit(1)
        )
        if association is None:
            raise ModelCatalogError("许可证未授权可用托管模型", status_code=503, status_category="routing_unassigned")
        model = self.get_model(association.model_id)
        provider = self.get_provider(model.provider_id)
        if not provider.enabled or not model.enabled:
            raise ModelCatalogError(
                "托管模型当前不可用",
                status_code=503,
                provider_id=provider.provider_id,
                model_id=model.model_id,
                status_category="routing_unavailable",
            )
        if model.last_test_status != "healthy":
            raise ModelCatalogError(
                "托管模型尚未通过健康检查",
                status_code=503,
                provider_id=provider.provider_id,
                model_id=model.model_id,
                status_category="routing_unhealthy",
            )
        try:
            api_key = decrypt_api_key(provider.encrypted_api_key)
        except ModelCatalogError as exc:
            raise ModelCatalogError(
                exc.detail,
                status_code=exc.status_code,
                provider_id=provider.provider_id,
                model_id=model.model_id,
                status_category="routing_credential_failed",
            ) from exc
        return (
            OpenAICompatibleCloudAIProvider(
                OpenAICompatibleCloudAIConfig(
                    endpoint=provider.endpoint,
                    api_key=api_key,
                    model=model.upstream_model_id,
                ),
                transport=transport,
            ),
            {"provider": "openai_compatible", "provider_id": provider.provider_id, "model_id": model.model_id},
        )

    def _validate_default_model(self, model: AIModel) -> None:
        provider = self.get_provider(model.provider_id)
        if not provider.enabled or not model.enabled or model.last_test_status != "healthy":
            raise ModelCatalogError("模型尚未通过健康测试，不能设为默认模型", status_code=409)

    def _validate_license_model(self, model: AIModel) -> None:
        provider = self.get_provider(model.provider_id)
        if not provider.enabled or not model.enabled or model.last_test_status != "healthy":
            raise ModelCatalogError("模型尚未通过健康测试，不能授权给许可证", status_code=409)

    def _model_is_referenced(self, model_id: str) -> bool:
        return bool(
            self.session.scalar(select(AIModel.model_id).where(AIModel.model_id == model_id, AIModel.is_global_default.is_(True)).limit(1))
            or self.session.scalar(select(LicenseAIModel.model_id).where(LicenseAIModel.model_id == model_id).limit(1))
        )

    def _provider_is_referenced(self, provider_id: str) -> bool:
        return bool(
            self.session.scalar(
                select(AIModel.model_id).where(AIModel.provider_id == provider_id, AIModel.is_global_default.is_(True)).limit(1)
            )
            or self.session.scalar(
                select(LicenseAIModel.model_id)
                .join(AIModel, AIModel.model_id == LicenseAIModel.model_id)
                .where(AIModel.provider_id == provider_id)
                .limit(1)
            )
        )

    def _record_test_result(
        self, provider: AIProvider, model: AIModel, test_status: str, started: float, error_category: str | None
    ) -> None:
        now = datetime.utcnow()
        latency = max(0, int((perf_counter() - started) * 1000))
        for item in (provider, model):
            item.last_tested_at = now
            item.last_test_status = test_status
            item.last_test_latency_ms = latency
            item.last_test_error_category = error_category
            if hasattr(item, "updated_at"):
                item.updated_at = now
        self._audit(
            "ai_provider_tested",
            {"provider_id": provider.provider_id, "model_id": model.model_id, "status": test_status, "latency_ms": latency, "error_category": error_category},
        )
        self.session.commit()
        self.session.refresh(provider)
        self.session.refresh(model)

    def _audit(self, event_type: str, payload: dict[str, Any]) -> None:
        self.session.add(CloudAuditLog(event_type=event_type, payload=payload))


def provider_to_dict(provider: AIProvider) -> dict[str, object]:
    return {
        "provider_id": provider.provider_id,
        "name": provider.name,
        "endpoint": provider.endpoint,
        "enabled": provider.enabled,
        "api_key_configured": bool(provider.encrypted_api_key),
        "created_at": provider.created_at.isoformat(),
        "updated_at": provider.updated_at.isoformat(),
        "last_tested_at": provider.last_tested_at.isoformat() if provider.last_tested_at else None,
        "last_test_status": provider.last_test_status,
        "last_test_latency_ms": provider.last_test_latency_ms,
        "last_test_error_category": provider.last_test_error_category,
    }


def model_to_dict(model: AIModel) -> dict[str, object]:
    return {
        "model_id": model.model_id,
        "provider_id": model.provider_id,
        "upstream_model_id": model.upstream_model_id,
        "display_name": model.display_name,
        "capabilities": model.capabilities or [],
        "enabled": model.enabled,
        "is_global_default": model.is_global_default,
        "created_at": model.created_at.isoformat(),
        "updated_at": model.updated_at.isoformat(),
        "last_tested_at": model.last_tested_at.isoformat() if model.last_tested_at else None,
        "last_test_status": model.last_test_status,
        "last_test_latency_ms": model.last_test_latency_ms,
        "last_test_error_category": model.last_test_error_category,
    }


def license_model_to_dict(association: LicenseAIModel, model: AIModel) -> dict[str, object]:
    return {
        "model_id": model.model_id,
        "alias": model.display_name,
        "capabilities": model.capabilities or [],
        "health": model.last_test_status,
        "available": bool(model.enabled and model.last_test_status == "healthy"),
        "is_default": association.is_default,
    }
