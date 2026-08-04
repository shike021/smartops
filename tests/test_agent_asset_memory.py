"""测试 AssetMemory —— 结构化、有界、过期、不含秘密。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from center.backend.app.agents.memory import (
    AssetMemoryContext,
    AssetMemoryRepository,
    AssetMemoryWrite,
)
from aiops_common.safe_text import assert_no_secret_material
from center.backend.app.models import AssetMemory, Base


# ---------------------------------------------------------------------------
# Test helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def session() -> Session:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


@pytest.fixture
def repo(session: Session) -> AssetMemoryRepository:
    return AssetMemoryRepository(session)


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# AssetMemoryWrite validation
# ---------------------------------------------------------------------------


class TestAssetMemoryWrite:
    @pytest.mark.parametrize(
        "secret_value",
        [
            "sk-live-1234567890abcdef1234567890",
            "ghp_1234567890abcdefghijklmnopqrstuvwxyz",
            "xoxb-1234567890-abcdefghijklmnopqrstuv",
            "AKIAIOSFODNN7EXAMPLE",
            "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.signature1234",
            "-----BEGIN OPENSSH PRIVATE KEY-----\nsecret\n-----END OPENSSH PRIVATE KEY-----",
        ],
    )
    def test_rejects_common_raw_secret_formats(self, secret_value: str) -> None:
        with pytest.raises(ValidationError, match="凭据"):
            AssetMemoryWrite(
                asset_id="asset_secret",
                category="diagnosis_summary",
                summary=f"诊断上下文包含 {secret_value}",
                confidence=0.5,
                source_session_id="ags_secret",
                source_object_type="diagnosis_task",
                source_object_id="diag_secret",
            )

    def test_valid_diagnosis_entry(self) -> None:
        entry = AssetMemoryWrite(
            asset_id="asset_001",
            category="diagnosis_summary",
            summary="磁盘使用率过高，疑似日志文件堆积",
            confidence=0.8,
            source_session_id="ags_test",
            source_object_type="diagnosis_task",
            source_object_id="diag_001",
            verified=False,
        )
        assert entry.category == "diagnosis_summary"
        assert entry.confidence == 0.8

    def test_valid_verified_fact(self) -> None:
        entry = AssetMemoryWrite(
            asset_id="asset_001",
            category="verified_fact",
            summary="Nginx 版本 1.24.0，配置文件位于 /etc/nginx/nginx.conf",
            confidence=1.0,
            source_session_id="ags_test",
            source_object_type="execution_action",
            source_object_id="act_001",
            verified=True,
        )
        assert entry.category == "verified_fact"
        assert entry.verified is True

    def test_diagnosis_requires_confidence(self) -> None:
        with pytest.raises(ValidationError):
            AssetMemoryWrite(
                asset_id="asset_001",
                category="diagnosis_summary",
                summary="磁盘问题",
                source_session_id="ags_test",
                source_object_type="diagnosis_task",
                source_object_id="diag_001",
            )

    def test_verified_fact_requires_verified(self) -> None:
        with pytest.raises(ValidationError):
            AssetMemoryWrite(
                asset_id="asset_001",
                category="verified_fact",
                summary="fact without verification",
                confidence=1.0,
                source_session_id="ags_test",
                source_object_type="execution_action",
                source_object_id="act_001",
                verified=False,
            )

    def test_rejects_secret_pem(self) -> None:
        with pytest.raises(ValidationError, match="PEM|secret|凭据"):
            AssetMemoryWrite(
                asset_id="asset_001",
                category="diagnosis_summary",
                summary="found key: -----BEGIN RSA PRIVATE KEY-----",
                confidence=0.5,
                source_session_id="ags_test",
                source_object_type="diagnosis_task",
                source_object_id="diag_002",
            )

    def test_rejects_bearer_token(self) -> None:
        with pytest.raises(ValidationError, match="Bearer|token|凭据"):
            AssetMemoryWrite(
                asset_id="asset_001",
                category="diagnosis_summary",
                summary="使用 Bearer sk-abc123 认证失败",
                confidence=0.5,
                source_session_id="ags_test",
                source_object_type="diagnosis_task",
                source_object_id="diag_003",
            )

    def test_rejects_api_key_pattern(self) -> None:
        with pytest.raises(ValidationError):
            AssetMemoryWrite(
                asset_id="asset_001",
                category="diagnosis_summary",
                summary="api_key=sk-1234567890abcdef",
                confidence=0.5,
                source_session_id="ags_test",
                source_object_type="diagnosis_task",
                source_object_id="diag_004",
            )

    def test_rejects_password_field(self) -> None:
        with pytest.raises(ValidationError):
            AssetMemoryWrite(
                asset_id="asset_001",
                category="diagnosis_summary",
                summary="password: admin123",
                confidence=0.5,
                source_session_id="ags_test",
                source_object_type="diagnosis_task",
                source_object_id="diag_005",
            )

    def test_rejects_bare_token_value(self) -> None:
        with pytest.raises(ValidationError):
            AssetMemoryWrite(
                asset_id="asset_001",
                category="diagnosis_summary",
                summary="回调返回 token: eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9",
                confidence=0.5,
                source_session_id="ags_test",
                source_object_type="diagnosis_task",
                source_object_id="diag_005",
            )

    def test_redact_secret_material_redacts_bare_token(self) -> None:
        from aiops_common.safe_text import redact_secret_material

        redacted = redact_secret_material("回调返回 token: eyJhbGciOiJIUzI1NiJ9 secret_value")
        assert "eyJhbGciOiJIUzI1NiJ9" not in redacted
        assert "[REDACTED]" in redacted

    def test_confidence_range(self) -> None:
        with pytest.raises(ValidationError):
            AssetMemoryWrite(
                asset_id="asset_001",
                category="diagnosis_summary",
                summary="test",
                confidence=1.5,
                source_session_id="ags_test",
                source_object_type="diagnosis_task",
                source_object_id="diag_006",
            )

    def test_confidence_not_negative(self) -> None:
        with pytest.raises(ValidationError):
            AssetMemoryWrite(
                asset_id="asset_001",
                category="diagnosis_summary",
                summary="test",
                confidence=-0.1,
                source_session_id="ags_test",
                source_object_type="diagnosis_task",
                source_object_id="diag_007",
            )


# ---------------------------------------------------------------------------
# AssetMemoryRepository write tests
# ---------------------------------------------------------------------------


class TestAssetMemoryWriteToDB:
    def test_write_prunes_active_records_to_category_limits(
        self,
        repo: AssetMemoryRepository,
        session: Session,
    ) -> None:
        for index in range(15):
            repo.write(
                AssetMemoryWrite(
                    asset_id="asset_bounded",
                    category="verified_fact",
                    summary=f"事实 {index}",
                    confidence=1.0,
                    source_session_id=f"ags_fact_{index}",
                    source_object_type="observation",
                    source_object_id=f"obs_{index}",
                    verified=True,
                )
            )
        for index in range(8):
            repo.write(
                AssetMemoryWrite(
                    asset_id="asset_bounded",
                    category="verified_action",
                    summary=f"执行结果 {index}",
                    confidence=1.0,
                    source_session_id=f"ags_action_{index}",
                    source_object_type="action",
                    source_object_id=f"act_{index}",
                    verified=True,
                )
            )

        active = session.query(AssetMemory).filter(
            AssetMemory.asset_id == "asset_bounded",
            AssetMemory.superseded_at.is_(None),
        ).all()
        assert sum(item.category != "verified_action" for item in active) == 10
        assert sum(item.category == "verified_action" for item in active) == 5

    def test_write_prunes_active_records_to_character_budget(
        self,
        repo: AssetMemoryRepository,
        session: Session,
    ) -> None:
        for index in range(5):
            repo.write(
                AssetMemoryWrite(
                    asset_id="asset_char_budget",
                    category="observation_note",
                    summary=f"{index}" + "检" * 1999,
                    confidence=0.8,
                    source_session_id=f"ags_chars_{index}",
                    source_object_type="observation",
                    source_object_id=f"obs_chars_{index}",
                )
            )

        active = session.query(AssetMemory).filter(
            AssetMemory.asset_id == "asset_char_budget",
            AssetMemory.superseded_at.is_(None),
        ).all()
        assert sum(len(item.summary) for item in active) <= 8000
        assert len(active) == 4

    def test_single_entry_cannot_exceed_context_budget(self) -> None:
        with pytest.raises(ValidationError):
            AssetMemoryWrite(
                asset_id="asset_too_long",
                category="observation_note",
                summary="检" * 8001,
                confidence=0.5,
                source_session_id="ags_too_long",
                source_object_type="observation",
                source_object_id="obs_too_long",
            )

    def test_write_and_read(self, repo: AssetMemoryRepository, session: Session) -> None:
        entry = AssetMemoryWrite(
            asset_id="asset_001",
            category="diagnosis_summary",
            summary="磁盘使用率 92%",
            confidence=0.75,
            source_session_id="ags_001",
            source_object_type="diagnosis_task",
            source_object_id="diag_001",
        )
        assert_no_secret_material(entry.model_dump(), path="asset_memory")
        memory = repo.write(entry)
        assert memory.memory_id is not None
        assert memory.asset_id == "asset_001"
        assert memory.category == "diagnosis_summary"
        assert memory.confidence == 0.75

    def test_write_with_expiry(self, repo: AssetMemoryRepository, session: Session) -> None:
        valid_until = _now() + timedelta(days=7)
        entry = AssetMemoryWrite(
            asset_id="asset_002",
            category="verified_fact",
            summary="磁盘扩容至 500GB",
            confidence=1.0,
            source_session_id="ags_002",
            source_object_type="execution_action",
            source_object_id="act_002",
            verified=True,
            valid_until=valid_until,
        )
        memory = repo.write(entry)
        assert memory.valid_until is not None


# ---------------------------------------------------------------------------
# AssetMemoryContext / build_context tests
# ---------------------------------------------------------------------------


class TestAssetMemoryContext:
    def test_context_excludes_expired(self, repo: AssetMemoryRepository, session: Session) -> None:
        expired = _now() - timedelta(days=1)
        entry = AssetMemoryWrite(
            asset_id="asset_003",
            category="verified_fact",
            summary="已过期的记录",
            confidence=1.0,
            source_session_id="ags_003",
            source_object_type="execution_action",
            source_object_id="act_003",
            verified=True,
        )
        memory = repo.write(entry)
        # 直接设置过期时间
        memory.valid_until = expired
        session.commit()

        ctx = repo.build_context(["asset_003"])
        assert len(ctx.facts) == 0

    def test_context_excludes_superseded(self, repo: AssetMemoryRepository, session: Session) -> None:
        entry = AssetMemoryWrite(
            asset_id="asset_004",
            category="verified_fact",
            summary="将被替代的记录",
            confidence=1.0,
            source_session_id="ags_004",
            source_object_type="execution_action",
            source_object_id="act_004",
            verified=True,
        )
        memory = repo.write(entry)
        memory.superseded_at = _now()
        session.commit()

        ctx = repo.build_context(["asset_004"])
        assert len(ctx.facts) == 0

    def test_context_max_10_facts_per_asset(self, repo: AssetMemoryRepository, session: Session) -> None:
        for i in range(15):
            entry = AssetMemoryWrite(
                asset_id="asset_005",
                category="verified_fact",
                summary=f"事实 {i}",
                confidence=1.0,
                source_session_id=f"ags_{i}",
                source_object_type="execution_action",
                source_object_id=f"act_{i}",
                verified=True,
            )
            repo.write(entry)

        ctx = repo.build_context(["asset_005"])
        assert len(ctx.facts) <= 10
        # 应该返回最新的 10 条
        assert "事实 14" in ctx.facts[0].summary

    def test_context_max_5_execution_results(self, repo: AssetMemoryRepository, session: Session) -> None:
        for i in range(8):
            entry = AssetMemoryWrite(
                asset_id="asset_006",
                category="verified_action",
                summary=f"执行结果 {i}",
                confidence=1.0,
                source_session_id=f"ags_{i}",
                source_object_type="execution_action",
                source_object_id=f"act_{i}",
                verified=True,
            )
            repo.write(entry)

        ctx = repo.build_context(["asset_006"])
        action_count = sum(1 for f in ctx.facts if f.category == "verified_action")
        assert action_count <= 5

    def test_context_truncation(self, repo: AssetMemoryRepository, session: Session) -> None:
        long_summary = "数据" * 4000  # exactly 8000 chars
        entry = AssetMemoryWrite(
            asset_id="asset_007",
            category="diagnosis_summary",
            summary=long_summary,
            confidence=0.5,
            source_session_id="ags_007",
            source_object_type="diagnosis_task",
            source_object_id="diag_007",
        )
        repo.write(entry)

        ctx = repo.build_context(["asset_007"])
        # 总字符数不能超过 8000
        total_chars = sum(len(f.summary) for f in ctx.facts)
        assert total_chars <= 8000

    def test_context_multiple_assets(self, repo: AssetMemoryRepository, session: Session) -> None:
        for asset_id in ["asset_a", "asset_b"]:
            entry = AssetMemoryWrite(
                asset_id=asset_id,
                category="verified_fact",
                summary=f"{asset_id} 的信息",
                confidence=1.0,
                source_session_id="ags_multi",
                source_object_type="execution_action",
                source_object_id=f"act_{asset_id}",
                verified=True,
            )
            repo.write(entry)

        ctx = repo.build_context(["asset_a", "asset_b"])
        asset_ids_in_ctx = {f.asset_id for f in ctx.facts}
        assert "asset_a" in asset_ids_in_ctx
        assert "asset_b" in asset_ids_in_ctx


# ---------------------------------------------------------------------------
# Supersede tests
# ---------------------------------------------------------------------------


class TestSupersede:
    def test_supersede_replaces_old_fact(self, repo: AssetMemoryRepository, session: Session) -> None:
        old = AssetMemoryWrite(
            asset_id="asset_010",
            category="verified_fact",
            summary="旧版本信息",
            confidence=1.0,
            source_session_id="ags_010",
            source_object_type="execution_action",
            source_object_id="act_010",
            verified=True,
        )
        old_memory = repo.write(old)

        new = AssetMemoryWrite(
            asset_id="asset_010",
            category="verified_fact",
            summary="新版本信息",
            confidence=1.0,
            source_session_id="ags_011",
            source_object_type="execution_action",
            source_object_id="act_011",
            verified=True,
        )
        new_memory = repo.write(new)

        # 替代旧记录
        repo.supersede(old_memory.memory_id, new_memory.memory_id)

        session.refresh(old_memory)
        assert old_memory.superseded_at is not None

    def test_superseded_not_in_context(self, repo: AssetMemoryRepository, session: Session) -> None:
        old = AssetMemoryWrite(
            asset_id="asset_011",
            category="verified_fact",
            summary="旧的事实",
            confidence=1.0,
            source_session_id="ags_012",
            source_object_type="execution_action",
            source_object_id="act_012",
            verified=True,
        )
        old_memory = repo.write(old)

        new = AssetMemoryWrite(
            asset_id="asset_011",
            category="verified_fact",
            summary="新的事实",
            confidence=1.0,
            source_session_id="ags_013",
            source_object_type="execution_action",
            source_object_id="act_013",
            verified=True,
        )
        new_memory = repo.write(new)
        repo.supersede(old_memory.memory_id, new_memory.memory_id)

        ctx = repo.build_context(["asset_011"])
        summaries = {f.summary for f in ctx.facts}
        assert "旧的事实" not in summaries
        assert "新的事实" in summaries


# ---------------------------------------------------------------------------
# Category validation tests
# ---------------------------------------------------------------------------


class TestCategories:
    def test_valid_categories(self) -> None:
        valid = {"diagnosis_summary", "verified_fact", "verified_action", "observation_note"}
        for cat in valid:
            entry = AssetMemoryWrite(
                asset_id="asset_020",
                category=cat,
                summary=f"{cat} 的测试条目",
                confidence=0.5,
                source_session_id="ags_cat",
                source_object_type="test",
                source_object_id=f"test_{cat}",
                verified=(cat in ("verified_fact", "verified_action")),
            )
            assert entry.category == cat

    def test_invalid_category_rejected(self) -> None:
        with pytest.raises(ValidationError):
            AssetMemoryWrite(
                asset_id="asset_020",
                category="raw_log",
                summary="原始日志内容",
                confidence=0.5,
                source_session_id="ags_cat",
                source_object_type="test",
                source_object_id="test_raw",
            )
