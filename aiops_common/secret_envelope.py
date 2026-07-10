from __future__ import annotations

import base64
import binascii
import os
import secrets

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


KEY_ENV_NAME = "SMARTOPS_CENTER_ENCRYPTION_KEY"
_AAD = b"smartops-secret-envelope:v2"


class SecretEnvelopeError(ValueError):
    pass


def generate_secret_key() -> str:
    return _b64url_encode(secrets.token_bytes(32))


def seal_secret(plaintext: str, key_text: str | None = None) -> str:
    key = _load_key(key_text)
    nonce = secrets.token_bytes(12)
    ciphertext = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), _AAD)
    return f"enc:v2:{_b64url_encode(nonce)}:{_b64url_encode(ciphertext)}"


def open_secret(envelope: str, key_text: str | None = None) -> str:
    if envelope.startswith("enc:v1:"):
        return _open_legacy_v1(envelope)
    if not envelope.startswith("enc:v2:"):
        raise SecretEnvelopeError("unsupported secret envelope version")

    parts = envelope.split(":", maxsplit=3)
    if len(parts) != 4:
        raise SecretEnvelopeError("invalid secret envelope")
    key = _load_key(key_text)
    try:
        nonce = _b64url_decode(parts[2])
        ciphertext = _b64url_decode(parts[3])
        plaintext = AESGCM(key).decrypt(nonce, ciphertext, _AAD)
        return plaintext.decode("utf-8")
    except (InvalidTag, ValueError, UnicodeDecodeError, binascii.Error) as exc:
        raise SecretEnvelopeError("secret envelope authentication failed") from exc


def upgrade_secret_envelope(envelope: str, key_text: str | None = None) -> str:
    if envelope.startswith("enc:v2:"):
        return envelope
    return seal_secret(open_secret(envelope, key_text), key_text)


def _load_key(key_text: str | None) -> bytes:
    configured = key_text or os.getenv(KEY_ENV_NAME)
    if not configured:
        raise SecretEnvelopeError(f"{KEY_ENV_NAME} is required")
    try:
        key = _b64url_decode(configured)
    except (ValueError, binascii.Error) as exc:
        raise SecretEnvelopeError(f"{KEY_ENV_NAME} must be a URL-safe Base64 32-byte key") from exc
    if len(key) != 32:
        raise SecretEnvelopeError(f"{KEY_ENV_NAME} must be a URL-safe Base64 32-byte key")
    return key


def _open_legacy_v1(envelope: str) -> str:
    try:
        return _b64url_decode(envelope.removeprefix("enc:v1:")).decode("utf-8")
    except (ValueError, UnicodeDecodeError, binascii.Error) as exc:
        raise SecretEnvelopeError("invalid legacy secret envelope") from exc


def _b64url_encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _b64url_decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.b64decode(value + padding, altchars=b"-_", validate=True)
