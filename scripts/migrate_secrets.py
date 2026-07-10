from __future__ import annotations

from sqlalchemy import select

from aiops_common.secret_envelope import upgrade_secret_envelope
from center.backend.app.db.session import SessionLocal, engine, initialize_database
from center.backend.app.models import Credential, IMChannel, LicenseStatus


def migrate_legacy_secrets() -> dict[str, int]:
    initialize_database(engine)
    counts = {"credentials": 0, "im_channels": 0, "license_tokens": 0}
    with SessionLocal() as session:
        for credential in session.scalars(select(Credential)):
            if credential.encrypted_secret.startswith("enc:v1:"):
                credential.encrypted_secret = upgrade_secret_envelope(credential.encrypted_secret)
                counts["credentials"] += 1

        for channel in session.scalars(select(IMChannel)):
            if channel.webhook_url_encrypted.startswith("enc:v1:"):
                channel.webhook_url_encrypted = upgrade_secret_envelope(channel.webhook_url_encrypted)
                counts["im_channels"] += 1
            if channel.signing_secret_encrypted and channel.signing_secret_encrypted.startswith("enc:v1:"):
                channel.signing_secret_encrypted = upgrade_secret_envelope(channel.signing_secret_encrypted)

        for license_status in session.scalars(select(LicenseStatus)):
            token = license_status.encrypted_license_token
            if token and token.startswith("enc:v1:"):
                license_status.encrypted_license_token = upgrade_secret_envelope(token)
                counts["license_tokens"] += 1

        session.commit()
    return counts


if __name__ == "__main__":
    result = migrate_legacy_secrets()
    print(
        "SmartOps sensitive-data migration completed: "
        f"credentials={result['credentials']}, "
        f"im_channels={result['im_channels']}, "
        f"license_tokens={result['license_tokens']}"
    )
