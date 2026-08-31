from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from aiops_common.crypto import canonical_json, sha256_hex
from aiops_common.safe_text import assert_no_secret_material
from center.backend.app.action.execution_capabilities import list_planning_capability_metadata
from center.backend.app.models import RiskPolicyVersion
from center.backend.app.schemas import RiskPolicyDraftUpdate
from center.backend.app.services.audit import record_audit


DEFAULT_POLICY_VERSION = "execution-risk-v1"
DEFAULT_RUNTIME_POLICY_DOCUMENT = {
    "risk_order": ["R0", "R1", "R2", "R3"],
    "r0": "auto_authorize_read_only",
    "r1": "approval_required_by_default",
    "r2": "system_admin_approval_required",
    "r3": "blocked",
}
DEFAULT_POLICY_HASH = sha256_hex(canonical_json(DEFAULT_RUNTIME_POLICY_DOCUMENT))

_LEVEL_SECURITY_BASELINE = {
    "R0": {
        "execution_mode": "auto",
        "approval_role": "none",
        "max_privilege": "read",
        "max_assets_range": (1, 1),
        "max_tool_calls_range": (1, 16),
        "grant_ttl_range": (1, 15),
    },
    "R1": {
        "execution_mode": "approval",
        "approval_role": "operations_user",
        "max_privilege": "controlled_write",
        "max_assets_range": (1, 10),
        "max_tool_calls_range": (1, 16),
        "grant_ttl_range": (1, 15),
    },
    "R2": {
        "execution_mode": "approval",
        "approval_role": "system_admin",
        "max_privilege": "privileged",
        "max_assets_range": (1, 50),
        "max_tool_calls_range": (1, 16),
        "grant_ttl_range": (1, 15),
    },
    "R3": {
        "execution_mode": "blocked",
        "approval_role": "dual_control",
        "max_privilege": "none",
        "max_assets_range": (0, 0),
        "max_tool_calls_range": (0, 0),
        "grant_ttl_range": (0, 0),
    },
    "R4": {
        "execution_mode": "offline",
        "approval_role": "offline",
        "max_privilege": "none",
        "max_assets_range": (0, 0),
        "max_tool_calls_range": (0, 0),
        "grant_ttl_range": (0, 0),
    },
}

DEFAULT_POLICY_DOCUMENT = {
    "schema_version": 1,
    "levels": [
        {
            "level": "R0",
            "name": "只读观察",
            "description": "仅获取状态和检查结果，不修改资产状态，可由策略自动授权执行。",
            "execution_mode": "auto",
            "approval_role": "none",
            "max_assets": 1,
            "max_tool_calls": 16,
            "grant_ttl_minutes": 15,
            "max_privilege": "read",
        },
        {
            "level": "R1",
            "name": "低风险变更",
            "description": "影响范围明确且可恢复的受控操作，需要运维人员或更高权限审批。",
            "execution_mode": "approval",
            "approval_role": "operations_user",
            "max_assets": 10,
            "max_tool_calls": 16,
            "grant_ttl_minutes": 15,
            "max_privilege": "controlled_write",
        },
        {
            "level": "R2",
            "name": "高权限变更",
            "description": "涉及系统配置、网络策略或高权限操作，必须由系统管理员审批。",
            "execution_mode": "approval",
            "approval_role": "system_admin",
            "max_assets": 50,
            "max_tool_calls": 16,
            "grant_ttl_minutes": 15,
            "max_privilege": "privileged",
        },
        {
            "level": "R3",
            "name": "禁止执行",
            "description": "危险、不可逆或无法形成确定授权范围的任务，本地中心禁止在线执行。",
            "execution_mode": "blocked",
            "approval_role": "dual_control",
            "max_assets": 0,
            "max_tool_calls": 0,
            "grant_ttl_minutes": 0,
            "max_privilege": "none",
        },
        {
            "level": "R4",
            "name": "线下处置",
            "description": "灾难性或制度禁止的操作，仅记录风险并转入线下变更流程。",
            "execution_mode": "offline",
            "approval_role": "offline",
            "max_assets": 0,
            "max_tool_calls": 0,
            "grant_ttl_minutes": 0,
            "max_privilege": "none",
        },
    ],
    "rules": [
        {
            "rule_id": "deterministic-maximum",
            "name": "确定性最高风险",
            "description": "模型建议、工具最低风险、命令权限、资产重要性和操作者权限取最高值。",
            "locked": True,
        },
        {
            "rule_id": "tool-floor",
            "name": "工具最低风险不可降低",
            "description": "页面配置和模型建议都不能降低已注册工具的最低风险等级。",
            "locked": True,
        },
        {
            "rule_id": "asset-scope",
            "name": "资产范围提升",
            "description": "任务资产数量超过当前等级上限时，自动提升到可覆盖该范围的风险等级。",
            "locked": True,
        },
    ],
}


class RiskPolicyError(ValueError):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


@dataclass(frozen=True)
class RiskPolicySnapshot:
    version: str
    policy_hash: str
    document: dict
    source: str


def default_policy_snapshot() -> RiskPolicySnapshot:
    return RiskPolicySnapshot(
        version=DEFAULT_POLICY_VERSION,
        policy_hash=DEFAULT_POLICY_HASH,
        document=deepcopy(DEFAULT_POLICY_DOCUMENT),
        source="builtin",
    )


def _record_snapshot(record: RiskPolicyVersion) -> RiskPolicySnapshot:
    return RiskPolicySnapshot(
        version=record.policy_version,
        policy_hash=record.policy_hash,
        document=deepcopy(record.document),
        source=record.status,
    )


def active_policy_snapshot(session: Session) -> RiskPolicySnapshot:
    record = session.scalar(
        select(RiskPolicyVersion)
        .where(RiskPolicyVersion.status == "published")
        .order_by(RiskPolicyVersion.version_number.desc())
    )
    return _record_snapshot(record) if record is not None else default_policy_snapshot()


def policy_snapshot_by_hash(session: Session, policy_hash: str) -> RiskPolicySnapshot:
    if policy_hash == DEFAULT_POLICY_HASH:
        return default_policy_snapshot()
    record = session.scalar(
        select(RiskPolicyVersion)
        .where(RiskPolicyVersion.policy_hash == policy_hash)
        .order_by(RiskPolicyVersion.version_number.desc())
    )
    if record is None:
        raise RiskPolicyError(409, "风险策略快照不存在，拒绝生成执行授权")
    return _record_snapshot(record)


def level_policy(document: dict, level: str) -> dict:
    for item in document.get("levels", []):
        if item.get("level") == level:
            return dict(item)
    return next(item for item in DEFAULT_POLICY_DOCUMENT["levels"] if item["level"] == level)


class RiskPolicyRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def response(self) -> dict:
        published = active_policy_snapshot(self.session)
        draft_record = self.session.scalar(
            select(RiskPolicyVersion).where(RiskPolicyVersion.status == "draft")
        )
        return {
            "published": self._snapshot_payload(published),
            "draft": self._record_payload(draft_record) if draft_record is not None else None,
            "tools": _tool_permissions(),
            "history": self._history(),
            "security_floor": "配置只能收紧风险边界，不能降低工具最低风险或绕过审批。",
        }

    def save_draft(self, payload: RiskPolicyDraftUpdate, actor_user_id: int) -> dict:
        document = _validated_document(payload)
        policy_hash = sha256_hex(canonical_json(document))
        record = self.session.scalar(
            select(RiskPolicyVersion).where(RiskPolicyVersion.status == "draft")
        )
        if record is None:
            highest = self.session.scalar(select(func.max(RiskPolicyVersion.version_number))) or 1
            version_number = max(2, int(highest) + 1)
            record = RiskPolicyVersion(
                policy_version=f"execution-risk-v{version_number}",
                version_number=version_number,
                status="draft",
                document=document,
                policy_hash=policy_hash,
                created_by_user_id=actor_user_id,
            )
            self.session.add(record)
        else:
            record.document = document
            record.policy_hash = policy_hash
            record.updated_at = datetime.now(timezone.utc)
        record_audit(
            self.session,
            "risk_policy_draft_saved",
            {"policy_version": record.policy_version, "policy_hash": policy_hash},
            source="console",
            object_type="risk_policy",
            object_id=record.policy_version,
            result="success",
            risk_level="medium",
            summary="风险策略草稿已保存",
        )
        self.session.commit()
        return self.response()

    def publish(self, actor_user_id: int) -> dict:
        draft = self.session.scalar(
            select(RiskPolicyVersion).where(RiskPolicyVersion.status == "draft")
        )
        if draft is None:
            raise RiskPolicyError(409, "当前没有可发布的风险策略草稿")
        now = datetime.now(timezone.utc)
        published = self.session.scalar(
            select(RiskPolicyVersion).where(RiskPolicyVersion.status == "published")
        )
        if published is not None:
            published.status = "superseded"
            published.updated_at = now
        draft.status = "published"
        draft.published_by_user_id = actor_user_id
        draft.published_at = now
        draft.updated_at = now
        record_audit(
            self.session,
            "risk_policy_published",
            {"policy_version": draft.policy_version, "policy_hash": draft.policy_hash},
            source="console",
            object_type="risk_policy",
            object_id=draft.policy_version,
            result="success",
            risk_level="high",
            summary="风险策略已发布",
        )
        self.session.commit()
        return self.response()

    def simulation_snapshot(self, use_draft: bool) -> RiskPolicySnapshot:
        if use_draft:
            draft = self.session.scalar(
                select(RiskPolicyVersion).where(RiskPolicyVersion.status == "draft")
            )
            if draft is not None:
                return _record_snapshot(draft)
        return active_policy_snapshot(self.session)

    def _history(self) -> list[dict]:
        rows = list(
            self.session.scalars(
                select(RiskPolicyVersion).order_by(RiskPolicyVersion.version_number.desc())
            )
        )
        history = [self._record_payload(row, include_document=False) for row in rows]
        history.append(
            {
                "version": DEFAULT_POLICY_VERSION,
                "status": "superseded" if any(row.status == "published" for row in rows) else "published",
                "policy_hash": DEFAULT_POLICY_HASH,
                "created_at": None,
                "published_at": None,
            }
        )
        return history

    @staticmethod
    def _snapshot_payload(snapshot: RiskPolicySnapshot) -> dict:
        return {
            "version": snapshot.version,
            "status": "published",
            "policy_hash": snapshot.policy_hash,
            "document": snapshot.document,
            "created_at": None,
            "published_at": None,
        }

    @staticmethod
    def _record_payload(record: RiskPolicyVersion, *, include_document: bool = True) -> dict:
        payload = {
            "version": record.policy_version,
            "status": record.status,
            "policy_hash": record.policy_hash,
            "created_at": record.created_at.isoformat() if record.created_at else None,
            "published_at": record.published_at.isoformat() if record.published_at else None,
        }
        if include_document:
            payload["document"] = deepcopy(record.document)
        return payload


def _validated_document(payload: RiskPolicyDraftUpdate) -> dict:
    levels = [item.model_dump(mode="json") for item in payload.levels]
    if [item["level"] for item in levels] != ["R0", "R1", "R2", "R3", "R4"]:
        raise RiskPolicyError(422, "风险等级必须按 R0 到 R4 完整提交")
    for item in levels:
        baseline = _LEVEL_SECURITY_BASELINE[item["level"]]
        for field in ("execution_mode", "approval_role", "max_privilege"):
            if item[field] != baseline[field]:
                raise RiskPolicyError(422, f"{item['level']} 的安全基线字段 {field} 不允许修改")
        for field, range_key in (
            ("max_assets", "max_assets_range"),
            ("max_tool_calls", "max_tool_calls_range"),
            ("grant_ttl_minutes", "grant_ttl_range"),
        ):
            lower, upper = baseline[range_key]
            if not lower <= item[field] <= upper:
                raise RiskPolicyError(422, f"{item['level']} 的 {field} 超出允许范围")
    document = {
        "schema_version": 1,
        "levels": levels,
        "rules": deepcopy(DEFAULT_POLICY_DOCUMENT["rules"]),
    }
    try:
        assert_no_secret_material(document, path="risk_policy_document")
    except ValueError as exc:
        raise RiskPolicyError(422, "风险策略中不能包含密码、Token 或其他敏感信息") from exc
    return document


def _tool_permissions() -> list[dict]:
    items = []
    for tool in list_planning_capability_metadata():
        risk_level = str(tool.get("risk_level") or "dynamic")
        items.append(
            {
                "tool_name": tool["tool_name"],
                "name": tool["name"],
                "description": tool["description"],
                "minimum_risk": risk_level,
                "required_privilege": tool["required_privilege"],
                "requires_approval": bool(tool["requires_approval"]),
                "locked": True,
            }
        )
    return items


__all__ = [
    "DEFAULT_POLICY_DOCUMENT",
    "DEFAULT_POLICY_HASH",
    "DEFAULT_POLICY_VERSION",
    "RiskPolicyError",
    "RiskPolicyRepository",
    "RiskPolicySnapshot",
    "active_policy_snapshot",
    "default_policy_snapshot",
    "level_policy",
    "policy_snapshot_by_hash",
]
