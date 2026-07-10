from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from aiops_common.secret_envelope import open_secret, seal_secret

from center.backend.app.models import Credential, SystemAuditLog
from center.backend.app.schemas import CredentialCreate


class CredentialRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def list(self) -> list[Credential]:
        return list(self.session.scalars(select(Credential).order_by(Credential.credential_id)))

    def create(self, payload: CredentialCreate) -> Credential:
        credential = Credential(
            credential_id=self._next_credential_id(),
            name=payload.name,
            username=payload.username,
            auth_type=payload.auth_type,
            encrypted_secret=encrypt_secret_ref(payload.secret_ref),
        )
        self.session.add(credential)
        self.session.add(
            SystemAuditLog(
                event_type="credential_created",
                payload={"credential_id": credential.credential_id, "auth_type": payload.auth_type},
            )
        )
        self.session.commit()
        self.session.refresh(credential)
        return credential

    def _next_credential_id(self) -> str:
        count = int(self.session.scalar(select(func.count()).select_from(Credential)) or 0)
        return f"cred_{count + 1:06d}"


def credential_to_dict(credential: Credential) -> dict[str, object]:
    return {
        "credential_id": credential.credential_id,
        "name": credential.name,
        "username": credential.username,
        "auth_type": credential.auth_type,
    }


def encrypt_secret_ref(secret_ref: str) -> str:
    return seal_secret(secret_ref)


def decrypt_secret_ref(encrypted_secret: str) -> str:
    return open_secret(encrypted_secret)
