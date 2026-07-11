from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def smartops_test_encryption_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "SMARTOPS_CENTER_ENCRYPTION_KEY",
        "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8",
    )
    monkeypatch.setenv("SMARTOPS_AUTH_DISABLED", "1")
