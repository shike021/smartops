from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from time import perf_counter
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from cloud.backend.app.models import (
    AIModel,
    AIModelRoute,
    AIModelRouteTarget,
    AIUsageRecord,
    CloudAuditLog,
    License,
    LicenseAIModel,
    LicenseAIModelRoute,
)
from cloud.backend.app.schemas import (
    AIModelCreate,
    AIModelUpdate,
    AIModelRouteCreate,
    AIModelRouteTargetsUpdate,
    AIModelRouteUpdate,
    LicenseAIModelsUpdate,
    LicenseAIModelRoutesUpdate,
)
from cloud.backend.app.services.ai_gateway import (
    CloudAIProviderError,
    CloudAITransport,
    CodexAppServerCloudAIProvider,
    OpenAICompatibleCloudAIConfig,
    OpenAICompatibleCloudAIProvider,
)


MODEL_CONFIGURATION_CONFLICT = "同一接口地址下，相同上游模型、推理强度和服务速度档位的配置已存在"


class ModelCatalogError(Exception):
    def __init__(
        self,
        detail: str,
        status_code: int = 400,
        *,
        provider_id: str | None = None,
        model_id: str | None = None,
        route_id: str | None = None,
        attempt_count: int = 0,
        status_category: str | None = None,
    ) -> None:
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code
        self.provider_id = provider_id
        self.model_id = model_id
        self.route_id = route_id
        self.attempt_count = attempt_count
        self.status_category = status_category


@dataclass(frozen=True)
class RoutedAnalysis:
    response: dict[str, Any]
    route_id: str | None
    provider_id: str | None
    model_id: str
    attempt_count: int
    latency_ms: int
    usage: dict[str, int | None]
    cached: bool = False


@dataclass(frozen=True)
class ResponsesProxyModel:
    route_id: str | None
    model: AIModel
    api_key: str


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
    def __init__(self, session: Session, codex_runtime: Any | None = None) -> None:
        self.session = session
        self.codex_runtime = codex_runtime

    def create_model(self, payload: AIModelCreate) -> AIModel:
        device_auth = payload.auth_type == "chatgpt_device_code"
        model = AIModel(
            model_id=f"model_{uuid.uuid4().hex}",
            provider_name=payload.provider_name.strip(),
            endpoint="codex://app-server" if device_auth else normalize_provider_endpoint(payload.endpoint or ""),
            encrypted_api_key="" if device_auth else encrypt_api_key(payload.api_key or ""),
            auth_type=payload.auth_type,
            adapter_type=payload.adapter_type,
            upstream_model_id=payload.upstream_model_id.strip(),
            reasoning_effort=payload.reasoning_effort.strip() if payload.reasoning_effort else None,
            service_tier=payload.service_tier.strip() if payload.service_tier else None,
            display_name=payload.display_name.strip(),
            capabilities=list(payload.capabilities),
            enabled=payload.enabled,
            structured_output_mode=payload.structured_output_mode,
            created_at=datetime.utcnow(),
            updated_at=datetime.utcnow(),
        )
        self.session.add(model)
        self._audit("ai_model_created", {"model_id": model.model_id})
        try:
            self.session.commit()
        except IntegrityError as exc:
            self.session.rollback()
            raise ModelCatalogError(MODEL_CONFIGURATION_CONFLICT, status_code=409) from exc
        self.session.refresh(model)
        return model

    def list_models(self) -> list[AIModel]:
        return list(self.session.scalars(select(AIModel).order_by(AIModel.created_at, AIModel.model_id)))

    def create_route(self, payload: AIModelRouteCreate) -> AIModelRoute:
        route = AIModelRoute(
            route_id=f"route_{uuid.uuid4().hex}",
            name=payload.name.strip(),
            workload=payload.workload,
            enabled=payload.enabled,
            created_at=datetime.utcnow(),
            updated_at=datetime.utcnow(),
        )
        self.session.add(route)
        self._audit("ai_model_route_created", {"route_id": route.route_id})
        try:
            self.session.commit()
        except IntegrityError as exc:
            self.session.rollback()
            raise ModelCatalogError("模型路由名称已存在", status_code=409) from exc
        self.session.refresh(route)
        return route

    def list_routes(self) -> list[AIModelRoute]:
        return list(self.session.scalars(select(AIModelRoute).order_by(AIModelRoute.created_at, AIModelRoute.route_id)))

    def get_route(self, route_id: str) -> AIModelRoute:
        route = self.session.get(AIModelRoute, route_id)
        if route is None:
            raise ModelCatalogError("模型路由不存在", status_code=404)
        return route

    def update_route(self, route_id: str, payload: AIModelRouteUpdate) -> AIModelRoute:
        route = self.get_route(route_id)
        fields = payload.model_fields_set
        if "enabled" in fields and payload.enabled is False and self._route_is_referenced(route_id):
            raise ModelCatalogError("模型路由仍被许可证授权引用，不能停用", status_code=409)
        if "name" in fields and payload.name is not None:
            route.name = payload.name.strip()
        if "enabled" in fields and payload.enabled is not None:
            route.enabled = payload.enabled
        if "workload" in fields and payload.workload is not None:
            route.workload = payload.workload
        route.updated_at = datetime.utcnow()
        self._audit("ai_model_route_updated", {"route_id": route_id})
        try:
            self.session.commit()
        except IntegrityError as exc:
            self.session.rollback()
            raise ModelCatalogError("模型路由名称已存在", status_code=409) from exc
        self.session.refresh(route)
        return route

    def delete_route(self, route_id: str) -> None:
        route = self.get_route(route_id)
        if self._route_is_referenced(route_id):
            raise ModelCatalogError("模型路由仍被许可证授权引用，不能删除", status_code=409)
        self.session.query(AIModelRouteTarget).filter(AIModelRouteTarget.route_id == route_id).delete(synchronize_session=False)
        self.session.delete(route)
        self._audit("ai_model_route_deleted", {"route_id": route_id})
        self.session.commit()

    def list_route_targets(self, route_id: str) -> list[tuple[AIModelRouteTarget, AIModel]]:
        self.get_route(route_id)
        return list(
            self.session.execute(
                select(AIModelRouteTarget, AIModel)
                .join(AIModel, AIModel.model_id == AIModelRouteTarget.model_id)
                .where(AIModelRouteTarget.route_id == route_id)
                .order_by(AIModelRouteTarget.priority, AIModelRouteTarget.model_id)
            )
        )

    def replace_route_targets(self, route_id: str, payload: AIModelRouteTargetsUpdate) -> list[AIModelRouteTarget]:
        self.get_route(route_id)
        targets = list(payload.targets)
        model_ids = [target.model_id for target in targets]
        priorities = [target.priority for target in targets]
        if len(model_ids) != len(set(model_ids)) or len(priorities) != len(set(priorities)):
            raise ModelCatalogError("路由目标和优先级不能重复")
        models = {model.model_id: model for model in self.session.scalars(select(AIModel).where(AIModel.model_id.in_(model_ids)))}
        if len(models) != len(model_ids):
            raise ModelCatalogError("路由目标包含不存在的模型")
        for model_id in model_ids:
            self._validate_license_model(models[model_id])
        self.session.query(AIModelRouteTarget).filter(AIModelRouteTarget.route_id == route_id).delete(synchronize_session=False)
        records = [
            AIModelRouteTarget(route_id=route_id, model_id=target.model_id, priority=target.priority, created_at=datetime.utcnow())
            for target in targets
        ]
        self.session.add_all(records)
        self._audit("ai_model_route_targets_replaced", {"route_id": route_id, "model_ids": model_ids})
        self.session.commit()
        return records

    def replace_license_routes(self, license_id: str, payload: LicenseAIModelRoutesUpdate) -> list[LicenseAIModelRoute]:
        if self.session.get(License, license_id) is None:
            raise ModelCatalogError("许可证不存在", status_code=404)
        route_ids = list(dict.fromkeys(payload.route_ids))
        if len(route_ids) != len(payload.route_ids) or payload.default_route_id not in route_ids:
            raise ModelCatalogError("允许路由和默认路由配置无效")
        routes = {route.route_id: route for route in self.session.scalars(select(AIModelRoute).where(AIModelRoute.route_id.in_(route_ids)))}
        # 也拉取 workload_routes 中引用的路由
        workload_route_ids = list(payload.workload_routes.values())
        if workload_route_ids:
            extra_routes = {route.route_id: route for route in self.session.scalars(select(AIModelRoute).where(AIModelRoute.route_id.in_(workload_route_ids)))}
            routes.update(extra_routes)
        if len(routes) != len(set(route_ids) | set(workload_route_ids)):
            raise ModelCatalogError("允许路由包含不存在的路由")
        for route_id in route_ids:
            route = routes[route_id]
            if not route.enabled or not self.list_route_targets(route_id):
                raise ModelCatalogError("路由必须启用且至少包含一个健康模型目标", status_code=409)
        self.session.query(LicenseAIModelRoute).filter(LicenseAIModelRoute.license_id == license_id).delete(synchronize_session=False)
        records: list[LicenseAIModelRoute] = []
        for route_id in route_ids:
            route = routes[route_id]
            records.append(LicenseAIModelRoute(
                license_id=license_id,
                route_id=route_id,
                workload=route.workload,
                is_default=route_id == payload.default_route_id,
                created_at=datetime.utcnow(),
            ))
        # 添加 workload 专用路由映射
        for workload, route_id in payload.workload_routes.items():
            if route_id not in route_ids:
                route = routes[route_id]
                records.append(LicenseAIModelRoute(
                    license_id=license_id,
                    route_id=route_id,
                    workload=workload,
                    is_default=False,
                    created_at=datetime.utcnow(),
                ))
        self.session.add_all(records)
        self._audit("license_ai_model_routes_updated", {
            "license_id": license_id,
            "route_ids": route_ids,
            "default_route_id": payload.default_route_id,
            "workload_routes": payload.workload_routes,
        })
        self.session.commit()
        return records

    def list_license_routes(self, license_id: str) -> list[tuple[LicenseAIModelRoute, AIModelRoute]]:
        if self.session.get(License, license_id) is None:
            raise ModelCatalogError("许可证不存在", status_code=404)
        return list(
            self.session.execute(
                select(LicenseAIModelRoute, AIModelRoute)
                .join(AIModelRoute, AIModelRoute.route_id == LicenseAIModelRoute.route_id)
                .where(LicenseAIModelRoute.license_id == license_id)
                .order_by(LicenseAIModelRoute.is_default.desc(), AIModelRoute.name)
            )
        )

    def get_model(self, model_id: str) -> AIModel:
        model = self.session.get(AIModel, model_id)
        if model is None:
            raise ModelCatalogError("AI 模型不存在", status_code=404)
        return model

    def update_model(self, model_id: str, payload: AIModelUpdate) -> AIModel:
        model = self.get_model(model_id)
        fields = payload.model_fields_set
        if "auth_type" in fields and payload.auth_type != model.auth_type:
            raise ModelCatalogError("认证方式不能直接变更，请新建模型")
        if "adapter_type" in fields and payload.adapter_type != model.adapter_type:
            raise ModelCatalogError("模型适配器不能直接变更，请新建模型")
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
        if "provider_name" in fields and payload.provider_name is not None:
            model.provider_name = payload.provider_name.strip()
        if "endpoint" in fields and payload.endpoint is not None:
            if model.auth_type == "chatgpt_device_code":
                raise ModelCatalogError("ChatGPT 网页验证模型不使用接口基础地址")
            model.endpoint = normalize_provider_endpoint(payload.endpoint)
        if "api_key" in fields:
            if model.auth_type == "chatgpt_device_code":
                raise ModelCatalogError("ChatGPT 网页验证模型不使用 API Key")
            if not payload.api_key and model.enabled:
                raise ModelCatalogError("启用中的模型不能清除 API Key")
            model.encrypted_api_key = encrypt_api_key(payload.api_key) if payload.api_key else ""
        if "adapter_type" in fields and payload.adapter_type is not None:
            model.adapter_type = payload.adapter_type
        if "upstream_model_id" in fields and payload.upstream_model_id is not None:
            model.upstream_model_id = payload.upstream_model_id.strip()
        if "reasoning_effort" in fields:
            if model.auth_type != "chatgpt_device_code":
                raise ModelCatalogError("API Key 认证模型不使用 ChatGPT 推理强度")
            model.reasoning_effort = payload.reasoning_effort.strip() if payload.reasoning_effort else None
        if "service_tier" in fields:
            if model.auth_type != "chatgpt_device_code":
                raise ModelCatalogError("API Key 认证模型不使用 ChatGPT 服务速度档位")
            model.service_tier = payload.service_tier.strip() if payload.service_tier else None
        if "capabilities" in fields and payload.capabilities is not None:
            model.capabilities = list(payload.capabilities)
        if "structured_output_mode" in fields and payload.structured_output_mode is not None:
            model.structured_output_mode = payload.structured_output_mode
        if "enabled" in fields and payload.enabled is not None:
            model.enabled = payload.enabled
        model.updated_at = datetime.utcnow()
        self._audit("ai_model_updated", {"model_id": model_id, "key_rotated": "api_key" in fields and bool(payload.api_key)})
        try:
            self.session.commit()
        except IntegrityError as exc:
            self.session.rollback()
            raise ModelCatalogError(MODEL_CONFIGURATION_CONFLICT, status_code=409) from exc
        self.session.refresh(model)
        return model

    def delete_model(self, model_id: str) -> None:
        model = self.get_model(model_id)
        if self._model_is_referenced(model_id):
            raise ModelCatalogError("模型仍被默认设置或许可证授权引用，不能删除", status_code=409)
        self.session.delete(model)
        self._audit("ai_model_deleted", {"model_id": model_id})
        self.session.commit()

    def test_model(self, model_id: str, transport: CloudAITransport) -> AIModel:
        model = self.get_model(model_id)
        if not model.enabled:
            raise ModelCatalogError("模型已停用，不能测试", status_code=409)
        started = perf_counter()
        try:
            self._model_client(model, transport).analyze_with_usage({"provider_test": True}, skip_validation=True)
        except CloudAIProviderError as exc:
            error_category = exc.category if model.auth_type == "chatgpt_device_code" else "provider_request_failed"
            self._record_test_result(model, "failed", started, error_category)
            raise ModelCatalogError("模型连通性测试失败", status_code=502)
        self._record_test_result(model, "healthy", started, None)
        return model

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
        if self.session.scalar(select(AIModel.model_id).limit(1)):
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
        model = AIModel(
            model_id=f"model_{uuid.uuid4().hex}",
            provider_name="默认模型服务",
            endpoint=normalize_provider_endpoint(endpoint),
            encrypted_api_key=encrypt_api_key(api_key),
            upstream_model_id=upstream_model_id,
            display_name="托管模型",
            capabilities=["analysis"],
            enabled=True,
            created_at=datetime.utcnow(),
            updated_at=datetime.utcnow(),
        )
        self.session.add(model)
        self.session.commit()
        try:
            self.test_model(model.model_id, transport)
        except ModelCatalogError:
            self._audit(
                "legacy_ai_environment_imported",
                {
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
                "model_id": model.model_id,
                "result": "success",
                "status_category": "healthy",
            },
        )
        self.session.commit()
        self.session.refresh(model)
        return model

    def analyze_for_license(
        self,
        license_id: str,
        installation_id: str,
        context: dict[str, Any],
        transport: CloudAITransport,
        *,
        workload: str = "incident_diagnosis",
        request_id: str | None = None,
        strict_validation: bool = False,
    ) -> RoutedAnalysis:
        context_hash = analysis_context_hash(workload, context)
        # 幂等检查：同一 installation + request_id 返回缓存结果
        if request_id is not None:
            existing = self.session.scalar(
                select(AIUsageRecord).where(
                    AIUsageRecord.installation_id == installation_id,
                    AIUsageRecord.request_id == request_id,
                )
            )
            if existing is not None and existing.cached_response is not None:
                if existing.context_hash is not None and existing.context_hash != context_hash:
                    raise ModelCatalogError(
                        "request_id 已绑定其他请求上下文",
                        status_code=409,
                        status_category="idempotency_context_mismatch",
                    )
                return RoutedAnalysis(
                    response=existing.cached_response,
                    route_id=existing.route_id,
                    provider_id=existing.provider_id,
                    model_id=existing.model_id or "",
                    attempt_count=existing.attempt_count,
                    latency_ms=existing.latency_ms or 0,
                    usage={
                        "prompt_tokens": existing.prompt_tokens,
                        "completion_tokens": existing.completion_tokens,
                        "total_tokens": existing.total_tokens,
                    },
                    cached=True,
                )

        # 按 workload 查找许可证路由
        route_association = self.session.scalar(
            select(LicenseAIModelRoute)
            .where(
                LicenseAIModelRoute.license_id == license_id,
                LicenseAIModelRoute.workload == workload,
            )
            .limit(1)
        )
        # 回退：查找许可证默认路由
        if route_association is None:
            route_association = self.session.scalar(
                select(LicenseAIModelRoute)
                .where(LicenseAIModelRoute.license_id == license_id, LicenseAIModelRoute.is_default.is_(True))
                .limit(1)
            )
        # 再回退：旧版 LicenseAIModel 直接绑定
        if route_association is None:
            association = self.session.scalar(
                select(LicenseAIModel)
                .where(LicenseAIModel.license_id == license_id, LicenseAIModel.is_default.is_(True))
                .limit(1)
            )
            if association is None:
                raise ModelCatalogError("许可证未授权可用托管模型", status_code=503, status_category="routing_unassigned")
            model = self.get_model(association.model_id)
            if not self._route_target_available(model):
                raise ModelCatalogError("托管模型当前不可用", status_code=503, model_id=model.model_id, status_category="routing_unavailable")
            started = perf_counter()
            try:
                client = self._model_client(model, transport)
                response, usage = client.analyze_with_usage(
                    context,
                    workload=workload,
                    strict_validation=strict_validation,
                )
            except CloudAIProviderError as exc:
                raise ModelCatalogError(
                    "托管模型调用失败",
                    status_code=502,
                    model_id=model.model_id,
                    status_category=exc.category,
                ) from exc
            return RoutedAnalysis(
                response=response,
                route_id=None,
                provider_id=None,
                model_id=model.model_id,
                attempt_count=1,
                latency_ms=max(0, int((perf_counter() - started) * 1000)),
                usage=usage,
            )

        route = self.get_route(route_association.route_id)
        if not route.enabled:
            raise ModelCatalogError(
                "许可证模型路由不可用", status_code=503, route_id=route.route_id, status_category="routing_unavailable"
            )
        targets = self.list_route_targets(route.route_id)
        if not targets:
            raise ModelCatalogError(
                "许可证模型路由未配置目标", status_code=503, route_id=route.route_id, status_category="routing_unassigned"
            )

        attempts = 0
        last_error: CloudAIProviderError | None = None
        last_model_id: str | None = None
        for _, model in targets:
            if not self._route_target_available(model):
                continue
            attempts += 1
            last_model_id = model.model_id
            started = perf_counter()
            try:
                upstream = self._model_client(model, transport)
                response, usage = upstream.analyze_with_usage(
                    context,
                    workload=workload,
                    strict_validation=strict_validation,
                )
            except CloudAIProviderError as exc:
                last_error = exc
                if exc.retryable:
                    self._record_retryable_failure(model)
                    continue
                raise ModelCatalogError(
                    "托管模型调用失败",
                    status_code=502,
                    model_id=model.model_id,
                    route_id=route.route_id,
                    attempt_count=attempts,
                    status_category=exc.category,
                ) from exc
            self._record_model_success(model)
            return RoutedAnalysis(
                response=response,
                route_id=route.route_id,
                provider_id=None,
                model_id=model.model_id,
                attempt_count=attempts,
                latency_ms=max(0, int((perf_counter() - started) * 1000)),
                usage=usage,
            )

        status_category = last_error.category if last_error else "routing_unavailable"
        raise ModelCatalogError(
            "托管模型调用失败" if last_error else "托管模型路由当前没有可用目标",
            status_code=502 if last_error else 503,
            model_id=last_model_id,
            route_id=route.route_id,
            attempt_count=attempts,
            status_category=status_category,
        )

    def resolve_responses_proxy_model(self, license_id: str) -> ResponsesProxyModel:
        """Resolve one license-authorized API-key model for a transparent Responses request."""
        route_association = self.session.scalar(
            select(LicenseAIModelRoute)
            .where(LicenseAIModelRoute.license_id == license_id, LicenseAIModelRoute.is_default.is_(True))
            .limit(1)
        )
        candidates: list[AIModel] = []
        route_id: str | None = None
        if route_association is not None:
            route = self.get_route(route_association.route_id)
            if route.enabled:
                route_id = route.route_id
                candidates = [model for _, model in self.list_route_targets(route.route_id)]
        else:
            association = self.session.scalar(
                select(LicenseAIModel)
                .where(LicenseAIModel.license_id == license_id, LicenseAIModel.is_default.is_(True))
                .limit(1)
            )
            if association is not None:
                candidates = [self.get_model(association.model_id)]

        for model in candidates:
            if not self._route_target_available(model):
                continue
            if model.auth_type != "api_key" or model.adapter_type != "openai_compatible":
                continue
            return ResponsesProxyModel(route_id=route_id, model=model, api_key=decrypt_api_key(model.encrypted_api_key))
        raise ModelCatalogError(
            "许可证未授权可用于 Responses 的 API Key 模型",
            status_code=503,
            route_id=route_id,
            status_category="responses_routing_unavailable",
        )

    def record_usage(
        self,
        *,
        request_id: str,
        license_id: str,
        installation_id: str,
        workload: str = "incident_diagnosis",
        result: str,
        status_category: str,
        route_id: str | None,
        provider_id: str | None,
        model_id: str | None,
        attempt_count: int,
        latency_ms: int | None,
        usage: dict[str, int | None] | None = None,
        cached_response: dict[str, Any] | None = None,
        context_hash: str | None = None,
    ) -> None:
        values = usage or {}
        self.session.add(
            AIUsageRecord(
                request_id=request_id,
                license_id=license_id,
                installation_id=installation_id,
                workload=workload,
                context_hash=context_hash,
                route_id=route_id,
                provider_id=provider_id,
                model_id=model_id,
                result=result,
                status_category=status_category,
                attempt_count=attempt_count,
                latency_ms=latency_ms,
                prompt_tokens=values.get("prompt_tokens"),
                completion_tokens=values.get("completion_tokens"),
                total_tokens=values.get("total_tokens"),
                cached_response=cached_response,
                created_at=datetime.utcnow(),
            )
        )
    def list_usage(self, *, license_id: str | None = None, installation_id: str | None = None, limit: int = 100) -> list[AIUsageRecord]:
        statement = select(AIUsageRecord).order_by(AIUsageRecord.created_at.desc()).limit(max(1, min(limit, 500)))
        if license_id:
            statement = statement.where(AIUsageRecord.license_id == license_id)
        if installation_id:
            statement = statement.where(AIUsageRecord.installation_id == installation_id)
        return list(self.session.scalars(statement))

    def _model_client(self, model: AIModel, transport: CloudAITransport) -> Any:
        if model.auth_type == "chatgpt_device_code":
            if model.adapter_type != "codex_app_server" or self.codex_runtime is None:
                raise CloudAIProviderError("ChatGPT 网页验证运行时不可用", retryable=False)
            return CodexAppServerCloudAIProvider(
                self.codex_runtime,
                model.upstream_model_id,
                reasoning_effort=model.reasoning_effort,
                service_tier=model.service_tier,
            )
        try:
            api_key = decrypt_api_key(model.encrypted_api_key)
        except ModelCatalogError as exc:
            raise CloudAIProviderError(exc.detail, retryable=False) from exc
        return OpenAICompatibleCloudAIProvider(
            OpenAICompatibleCloudAIConfig(
                endpoint=model.endpoint,
                api_key=api_key,
                model=model.upstream_model_id,
                structured_output_mode=model.structured_output_mode,
            ),
            transport=transport,
        )

    def _route_target_available(self, model: AIModel) -> bool:
        now = datetime.utcnow()
        return bool(
            model.enabled
            and model.last_test_status == "healthy"
            and (model.circuit_open_until is None or model.circuit_open_until <= now)
        )

    def _record_retryable_failure(self, model: AIModel) -> None:
        model.consecutive_retryable_failures += 1
        if model.consecutive_retryable_failures >= 3:
            model.circuit_open_until = datetime.utcnow().replace(microsecond=0) + timedelta(minutes=2)
        model.updated_at = datetime.utcnow()

    def _record_model_success(self, model: AIModel) -> None:
        model.consecutive_retryable_failures = 0
        model.circuit_open_until = None
        model.updated_at = datetime.utcnow()

    def _validate_default_model(self, model: AIModel) -> None:
        if not model.enabled or model.last_test_status != "healthy":
            raise ModelCatalogError("模型尚未通过健康测试，不能设为默认模型", status_code=409)

    def _validate_license_model(self, model: AIModel) -> None:
        if not model.enabled or model.last_test_status != "healthy":
            raise ModelCatalogError("模型尚未通过健康测试，不能授权给许可证", status_code=409)

    def _model_is_referenced(self, model_id: str) -> bool:
        return bool(
            self.session.scalar(select(AIModel.model_id).where(AIModel.model_id == model_id, AIModel.is_global_default.is_(True)).limit(1))
            or self.session.scalar(select(LicenseAIModel.model_id).where(LicenseAIModel.model_id == model_id).limit(1))
            or self.session.scalar(select(AIModelRouteTarget.model_id).where(AIModelRouteTarget.model_id == model_id).limit(1))
        )

    def _route_is_referenced(self, route_id: str) -> bool:
        return bool(
            self.session.scalar(
                select(LicenseAIModelRoute.route_id).where(LicenseAIModelRoute.route_id == route_id).limit(1)
            )
        )

    def _record_test_result(self, model: AIModel, test_status: str, started: float, error_category: str | None) -> None:
        now = datetime.utcnow()
        latency = max(0, int((perf_counter() - started) * 1000))
        model.last_tested_at = now
        model.last_test_status = test_status
        model.last_test_latency_ms = latency
        model.last_test_error_category = error_category
        model.updated_at = now
        self._audit(
            "ai_model_tested",
            {"model_id": model.model_id, "status": test_status, "latency_ms": latency, "error_category": error_category},
        )
        self.session.commit()
        self.session.refresh(model)

    def _audit(self, event_type: str, payload: dict[str, Any]) -> None:
        self.session.add(CloudAuditLog(event_type=event_type, payload=payload))


def analysis_context_hash(workload: str, context: dict[str, Any]) -> str:
    payload = json.dumps(
        {"workload": workload, "context": context},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def model_to_dict(model: AIModel) -> dict[str, object]:
    return {
        "model_id": model.model_id,
        "provider_name": model.provider_name,
        "endpoint": model.endpoint,
        "auth_type": model.auth_type,
        "adapter_type": model.adapter_type,
        "api_key_configured": bool(model.encrypted_api_key),
        "upstream_model_id": model.upstream_model_id,
        "reasoning_effort": model.reasoning_effort,
        "service_tier": model.service_tier,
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
        "circuit_open": bool(model.circuit_open_until and model.circuit_open_until > datetime.utcnow()),
        "structured_output_mode": model.structured_output_mode,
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


def route_to_dict(route: AIModelRoute, targets: list[tuple[AIModelRouteTarget, AIModel]] | None = None) -> dict[str, object]:
    return {
        "route_id": route.route_id,
        "name": route.name,
        "workload": route.workload,
        "enabled": route.enabled,
        "target_count": len(targets or []),
        "targets": [
            {
                "model_id": model.model_id,
                "model_name": model.display_name,
                "provider_name": model.provider_name,
                "priority": target.priority,
                "available": bool(model.enabled and model.last_test_status == "healthy" and not (model.circuit_open_until and model.circuit_open_until > datetime.utcnow())),
            }
            for target, model in (targets or [])
        ],
        "created_at": route.created_at.isoformat(),
        "updated_at": route.updated_at.isoformat(),
    }


def license_route_to_dict(association: LicenseAIModelRoute, route: AIModelRoute) -> dict[str, object]:
    return {
        "route_id": route.route_id,
        "alias": route.name,
        "workload": route.workload,
        "enabled": route.enabled,
        "is_default": association.is_default,
    }


def usage_to_dict(record: AIUsageRecord) -> dict[str, object]:
    return {
        "request_id": record.request_id,
        "license_id": record.license_id,
        "installation_id": record.installation_id,
        "workload": record.workload,
        "route_id": record.route_id,
        "provider_id": record.provider_id,
        "model_id": record.model_id,
        "result": record.result,
        "status_category": record.status_category,
        "attempt_count": record.attempt_count,
        "latency_ms": record.latency_ms,
        "prompt_tokens": record.prompt_tokens,
        "completion_tokens": record.completion_tokens,
        "total_tokens": record.total_tokens,
        "created_at": record.created_at.isoformat(),
    }
