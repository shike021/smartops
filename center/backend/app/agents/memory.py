"""Asset Memory —— 结构化、有界、过期、不含秘密。

每个资产最多保留 10 条有效事实 + 5 条执行结果，总字符数不超过 8000。
自动排除过期和被替代的记录，且拒绝包含凭据的内容。
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone

from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from center.backend.app.models import AssetMemory

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

VALID_CATEGORIES = frozenset({
    "diagnosis_summary",
    "verified_fact",
    "verified_action",
    "observation_note",
})
MAX_FACTS_PER_ASSET = 10
MAX_EXECUTION_RESULTS = 5
MAX_CONTEXT_CHARS = 8000
MAX_SUPERSEDED_PER_ASSET = 50

# Secret patterns: reject PEM, Bearer tokens, API key patterns, password fields
_SECRET_PATTERNS = [
    (re.compile(r"-----BEGIN\s+(RSA|EC|DSA|OPENSSH|PGP)\s+PRIVATE\s+KEY", re.IGNORECASE), "PEM"),
    (re.compile(r"Bearer\s+[A-Za-z0-9._\-]{8,}", re.IGNORECASE), "Bearer"),
    (re.compile(r"api_key\s*[=:]\s*[A-Za-z0-9_\-]{10,}", re.IGNORECASE), "API key"),
    (re.compile(r"(password|passwd|private_key|token|secret)\s*[=:]\s*\S{4,}", re.IGNORECASE), "credential field"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"), "API key"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b", re.IGNORECASE), "access token"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{20,}\b", re.IGNORECASE), "access token"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "cloud access key"),
    (re.compile(r"\b[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{8,}\b"), "JWT"),
]


def _scan_for_secrets(text: str) -> None:
    for pattern, label in _SECRET_PATTERNS:
        if pattern.search(text):
            raise ValueError(f"Summary 包含疑似{label}凭据，拒绝写入")


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------


class AssetMemoryWrite(BaseModel):
    """结构化记忆写入请求，带输入校验和秘密扫描。"""

    asset_id: str = Field(min_length=1, max_length=64)
    category: str
    summary: str = Field(min_length=1, max_length=MAX_CONTEXT_CHARS)
    confidence: float = Field(ge=0, le=1)
    source_session_id: str = Field(min_length=1, max_length=64)
    source_object_type: str = Field(min_length=1, max_length=64)
    source_object_id: str = Field(min_length=1, max_length=64)
    verified: bool = False
    valid_until: datetime | None = None

    @field_validator("category")
    @classmethod
    def _check_category(cls, v: str) -> str:
        if v not in VALID_CATEGORIES:
            raise ValueError(f"无效类别：{v}，允许值：{', '.join(sorted(VALID_CATEGORIES))}")
        return v

    @field_validator("summary")
    @classmethod
    def _reject_secrets(cls, v: str) -> str:
        _scan_for_secrets(v)
        return v

    @model_validator(mode="after")
    def _check_category_rules(self) -> "AssetMemoryWrite":
        if self.category == "diagnosis_summary" and self.confidence is None:
            raise ValueError("diagnosis_summary 类别必须提供 confidence")
        if self.category in ("verified_fact", "verified_action") and not self.verified:
            raise ValueError(f"{self.category} 类别必须 verified=True")
        return self


@dataclass
class AssetMemoryFact:
    """构建上下文时使用的轻量事实对象。"""

    memory_id: str
    asset_id: str
    category: str
    summary: str
    confidence: float
    verified: bool
    created_at: datetime


@dataclass
class AssetMemoryContext:
    """面向模型调用消费的结构化记忆上下文。"""

    facts: list[AssetMemoryFact] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Repository
# ---------------------------------------------------------------------------


class AssetMemoryRepository:
    """资产管理记忆的持久化仓储。"""

    def __init__(self, session: Session) -> None:
        self._session = session

    def write(self, entry: AssetMemoryWrite) -> AssetMemory:
        _scan_for_secrets(entry.summary)
        memory = AssetMemory(
            memory_id=f"amm_{uuid.uuid4().hex[:20]}",
            asset_id=entry.asset_id,
            category=entry.category,
            summary=entry.summary,
            confidence=entry.confidence,
            source_session_id=entry.source_session_id,
            source_object_type=entry.source_object_type,
            source_object_id=entry.source_object_id,
            verified=entry.verified,
            valid_until=entry.valid_until,
        )
        self._session.add(memory)
        self._session.flush()
        self._prune_asset(entry.asset_id, superseded_by=memory.memory_id)
        self._session.commit()
        return memory

    def _prune_asset(self, asset_id: str, *, superseded_by: str) -> None:
        now = datetime.now(timezone.utc)
        expired = self._session.query(AssetMemory).filter(
            AssetMemory.asset_id == asset_id,
            AssetMemory.superseded_at.is_(None),
            AssetMemory.valid_until.is_not(None),
            AssetMemory.valid_until <= now,
        ).all()
        for item in expired:
            item.superseded_at = now
            item.superseded_by = superseded_by

        active = self._session.query(AssetMemory).filter(
            AssetMemory.asset_id == asset_id,
            AssetMemory.superseded_at.is_(None),
            or_(
                AssetMemory.valid_until.is_(None),
                AssetMemory.valid_until > now,
            ),
        ).order_by(AssetMemory.created_at.desc(), AssetMemory.memory_id.desc()).all()
        newest = next(
            (item for item in active if item.memory_id == superseded_by),
            None,
        )
        ordered = ([newest] if newest is not None else []) + [
            item for item in active if item.memory_id != superseded_by
        ]
        fact_count = 0
        action_count = 0
        total_chars = 0
        for item in ordered:
            is_action = item.category == "verified_action"
            category_allowed = (
                action_count < MAX_EXECUTION_RESULTS
                if is_action
                else fact_count < MAX_FACTS_PER_ASSET
            )
            chars_allowed = total_chars + len(item.summary) <= MAX_CONTEXT_CHARS
            if category_allowed and chars_allowed:
                total_chars += len(item.summary)
                if is_action:
                    action_count += 1
                else:
                    fact_count += 1
                continue
            item.superseded_at = now
            item.superseded_by = superseded_by

        self._session.flush()
        historical = self._session.query(AssetMemory).filter(
            AssetMemory.asset_id == asset_id,
            AssetMemory.superseded_at.is_not(None),
        ).order_by(
            AssetMemory.superseded_at.desc(),
            AssetMemory.created_at.desc(),
        ).all()
        for item in historical[MAX_SUPERSEDED_PER_ASSET:]:
            self._session.delete(item)

    def supersede(self, old_memory_id: str, new_memory_id: str) -> None:
        old = self._session.query(AssetMemory).filter(
            AssetMemory.memory_id == old_memory_id
        ).one_or_none()
        if old is None:
            return
        old.superseded_at = datetime.now(timezone.utc)
        old.superseded_by = new_memory_id
        self._session.commit()

    def build_context(self, asset_ids: list[str]) -> AssetMemoryContext:
        now = datetime.now(timezone.utc)
        memories = (
            self._session.query(AssetMemory)
            .filter(
                AssetMemory.asset_id.in_(asset_ids),
                AssetMemory.superseded_at.is_(None),
                or_(
                    AssetMemory.valid_until.is_(None),
                    AssetMemory.valid_until > now,
                ),
            )
            .order_by(AssetMemory.asset_id, AssetMemory.created_at.desc())
            .all()
        )

        per_asset_map: dict[str, list[AssetMemory]] = {}
        for m in memories:
            per_asset_map.setdefault(m.asset_id, []).append(m)

        selected: list[AssetMemory] = []
        for asset_id in asset_ids:
            entries = per_asset_map.get(asset_id, [])
            facts = [e for e in entries if e.category != "verified_action"]
            actions = [e for e in entries if e.category == "verified_action"]
            selected.extend(facts[:MAX_FACTS_PER_ASSET])
            selected.extend(actions[:MAX_EXECUTION_RESULTS])

        # Truncate to total char limit
        total_chars = 0
        truncated: list[AssetMemory] = []
        for m in sorted(selected, key=lambda x: x.created_at, reverse=True):
            inc = len(m.summary)
            if total_chars + inc > MAX_CONTEXT_CHARS:
                break
            truncated.append(m)
            total_chars += inc

        facts = [
            AssetMemoryFact(
                memory_id=m.memory_id,
                asset_id=m.asset_id,
                category=m.category,
                summary=m.summary,
                confidence=m.confidence,
                verified=m.verified,
                created_at=m.created_at,
            )
            for m in truncated
        ]

        return AssetMemoryContext(facts=facts)
