from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, is_dataclass
from typing import Any


_SECRET_FIELD = re.compile(
    r"(?:^|_)(?:password|passwd|pwd|secret|token|api_?key|private_?key|"
    r"ssh_?key|access_?key|authorization|cookie|encrypted_?secret)(?:$|_)",
    re.IGNORECASE,
)

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"-----BEGIN\s+(?:RSA|EC|DSA|OPENSSH|PGP)\s+PRIVATE\s+KEY-----"
            r"(?:.*?-----END\s+(?:RSA|EC|DSA|OPENSSH|PGP)\s+PRIVATE\s+KEY-----)?",
            re.IGNORECASE | re.DOTALL,
        ),
        "private key",
    ),
    (re.compile(r"\bBearer\s+[A-Za-z0-9._~+\-/=]{8,}", re.IGNORECASE), "Bearer token"),
    (
        re.compile(
            r"\b(?:api_?key|password|passwd|private_?key|access_?token|secret|token)"
            r"\s*[=:]\s*[^\s,;]{4,}",
            re.IGNORECASE,
        ),
        "credential field",
    ),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"), "API key"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b", re.IGNORECASE), "access token"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{20,}\b", re.IGNORECASE), "access token"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "cloud access key"),
    (
        re.compile(r"\b[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{8,}\b"),
        "JWT",
    ),
)


def redact_secret_material(text: str) -> str:
    redacted = text
    for pattern, _label in _SECRET_PATTERNS:
        redacted = pattern.sub("[REDACTED]", redacted)
    return redacted


def assert_no_secret_material(value: object, *, path: str) -> None:
    """Recursively reject secret-bearing fields and recognizable raw secrets."""

    _assert_safe(_plain_value(value), path=path)


def _plain_value(value: object) -> object:
    if hasattr(value, "model_dump"):
        return value.model_dump()  # type: ignore[union-attr]
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    return value


def _assert_safe(value: object, *, path: str) -> None:
    if isinstance(value, Mapping):
        for raw_key, child in value.items():
            key = str(raw_key)
            child_path = f"{path}.{key}"
            if _SECRET_FIELD.search(_normalize_field_name(key)) and child not in (None, "", False, [], {}):
                raise ValueError(f"{child_path} 包含秘密字段或凭据，拒绝处理")
            _assert_safe(_plain_value(child), path=child_path)
        return
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for index, child in enumerate(value):
            _assert_safe(_plain_value(child), path=f"{path}[{index}]")
        return
    if isinstance(value, bytes):
        text = value.decode("utf-8", errors="replace")
    elif isinstance(value, str):
        text = value
    else:
        return
    for pattern, label in _SECRET_PATTERNS:
        if pattern.search(text):
            raise ValueError(f"{path} 包含疑似{label}凭据，拒绝处理")


def _normalize_field_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", value)).lower()
