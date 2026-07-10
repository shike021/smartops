from __future__ import annotations

import base64

import pytest

from aiops_common.secret_envelope import (
    SecretEnvelopeError,
    generate_secret_key,
    open_secret,
    seal_secret,
    upgrade_secret_envelope,
)


def test_v2_secret_envelope_encrypts_with_random_nonce_and_round_trips() -> None:
    key = generate_secret_key()

    first = seal_secret("customer-secret", key)
    second = seal_secret("customer-secret", key)

    assert first.startswith("enc:v2:")
    assert second.startswith("enc:v2:")
    assert first != second
    assert "customer-secret" not in first
    assert open_secret(first, key) == "customer-secret"
    assert open_secret(second, key) == "customer-secret"


def test_v2_secret_envelope_rejects_tampering_and_wrong_key() -> None:
    key = generate_secret_key()
    envelope = seal_secret("approval-token", key)
    replacement = "A" if envelope[-1] != "A" else "B"
    tampered = f"{envelope[:-1]}{replacement}"

    with pytest.raises(SecretEnvelopeError, match="authentication"):
        open_secret(tampered, key)

    with pytest.raises(SecretEnvelopeError, match="authentication"):
        open_secret(envelope, generate_secret_key())


def test_secret_envelope_reads_legacy_v1_for_migration_only() -> None:
    encoded = base64.urlsafe_b64encode(b"legacy-secret").decode("ascii").rstrip("=")

    assert open_secret(f"enc:v1:{encoded}", generate_secret_key()) == "legacy-secret"


def test_secret_envelope_requires_a_valid_32_byte_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SMARTOPS_CENTER_ENCRYPTION_KEY", raising=False)

    with pytest.raises(SecretEnvelopeError, match="SMARTOPS_CENTER_ENCRYPTION_KEY"):
        seal_secret("secret")

    with pytest.raises(SecretEnvelopeError, match="32-byte"):
        seal_secret("secret", "not-a-valid-key")


def test_upgrade_secret_envelope_rewrites_v1_and_keeps_v2_stable() -> None:
    key = generate_secret_key()
    encoded = base64.urlsafe_b64encode(b"legacy-secret").decode("ascii").rstrip("=")

    upgraded = upgrade_secret_envelope(f"enc:v1:{encoded}", key)

    assert upgraded.startswith("enc:v2:")
    assert open_secret(upgraded, key) == "legacy-secret"
    assert upgrade_secret_envelope(upgraded, key) == upgraded
