from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from aiops_common.approvals import (
    ApprovalTokenError,
    ApprovalTokenService,
    InMemoryApprovalTokenStore,
)
from aiops_common.license import (
    LicenseClaims,
    LicensePolicy,
    LicenseTokenError,
    sign_license_token,
    verify_license_token,
)


def test_license_token_rejects_tampering() -> None:
    now = datetime(2026, 7, 2, tzinfo=timezone.utc)
    claims = LicenseClaims(
        license_id="lic_001",
        customer_id="cust_001",
        partner_id="partner_001",
        installation_id="inst_001",
        max_assets=500,
        enabled_features=["collection", "ai_analysis", "playbook_execution", "weekly_report"],
        allowed_modes=["playbook"],
        issued_at=now - timedelta(minutes=5),
        expires_at=now + timedelta(days=30),
        grace_period_days=7,
    )

    token = sign_license_token(claims, secret="cloud-signing-secret")
    assert verify_license_token(token, secret="cloud-signing-secret", now=now) == claims

    header, payload, signature = token.split(".")
    tampered_payload = payload[:-1] + ("A" if payload[-1] != "A" else "B")
    with pytest.raises(LicenseTokenError, match="signature"):
        verify_license_token(f"{header}.{tampered_payload}.{signature}", secret="cloud-signing-secret", now=now)


def test_license_policy_allows_collection_during_grace_but_blocks_ai_and_execution() -> None:
    now = datetime(2026, 7, 2, tzinfo=timezone.utc)
    claims = LicenseClaims(
        license_id="lic_001",
        customer_id="cust_001",
        partner_id="partner_001",
        installation_id="inst_001",
        max_assets=500,
        enabled_features=["collection", "ai_analysis", "playbook_execution", "weekly_report"],
        allowed_modes=["playbook"],
        issued_at=now - timedelta(days=10),
        expires_at=now + timedelta(days=20),
        grace_period_days=7,
    )
    policy = LicensePolicy(now=now, heartbeat_timeout=timedelta(hours=24))

    grace_state = policy.evaluate(claims, last_heartbeat_at=now - timedelta(days=2))
    assert grace_state.status == "grace"
    assert grace_state.can("collection")
    assert grace_state.can("weekly_report")
    assert not grace_state.can("asset_write")
    assert not grace_state.can("ai_analysis")
    assert not grace_state.can("playbook_execution")

    restricted_state = policy.evaluate(claims, last_heartbeat_at=now - timedelta(days=10))
    assert restricted_state.status == "read_only"
    assert restricted_state.can("read")
    assert not restricted_state.can("collection")
    assert not restricted_state.can("weekly_report")


def test_approval_token_is_single_use_short_lived_and_r1_only() -> None:
    now = datetime(2026, 7, 2, 10, 0, tzinfo=timezone.utc)
    store = InMemoryApprovalTokenStore()
    service = ApprovalTokenService(secret="center-approval-secret", store=store, ttl=timedelta(minutes=15))

    token = service.issue(
        approval_request_id="apr_001",
        action="approve",
        risk_level="R1",
        channel_id="feishu_ops",
        approval_group="ops-oncall",
        now=now,
    )

    decision = service.consume(token, now=now + timedelta(minutes=1), source_ip="10.0.0.8", user_agent="FeishuBot")
    assert decision.approval_request_id == "apr_001"
    assert decision.channel_id == "feishu_ops"
    assert decision.approval_group == "ops-oncall"
    assert decision.source_ip == "10.0.0.8"

    with pytest.raises(ApprovalTokenError, match="used"):
        service.consume(token, now=now + timedelta(minutes=2), source_ip="10.0.0.9", user_agent="FeishuBot")

    expired = service.issue(
        approval_request_id="apr_002",
        action="approve",
        risk_level="R1",
        channel_id="dingtalk_ops",
        approval_group="ops-oncall",
        now=now,
    )
    with pytest.raises(ApprovalTokenError, match="expired"):
        service.consume(expired, now=now + timedelta(minutes=16), source_ip="10.0.0.9", user_agent="DingTalk")

    with pytest.raises(ApprovalTokenError, match="R1"):
        service.issue(
            approval_request_id="apr_003",
            action="approve",
            risk_level="R2",
            channel_id="wecom_ops",
            approval_group="ops-oncall",
            now=now,
        )

