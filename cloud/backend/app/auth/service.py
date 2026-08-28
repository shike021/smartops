from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime

from fastapi import Depends, HTTPException, Request, status
from pydantic import BaseModel
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from aiops_common.auth import hash_password, hash_session_token, new_session_token, session_expiry, verify_password
from cloud.backend.app.db.session import get_session
from cloud.backend.app.models import CloudAdminUser, CloudAuthSession


CLOUD_SESSION_COOKIE = "smartops_cloud_session"


class LoginRequest(BaseModel):
    username: str
    password: str


@dataclass(frozen=True)
class AuthenticatedCloudUser:
    id: int
    username: str

    def response(self) -> dict[str, str]:
        return {"username": self.username, "role": "cloud_admin", "role_label": "内部管理员"}


def authenticate(payload: LoginRequest, session: Session) -> tuple[AuthenticatedCloudUser, str]:
    configured_username = os.getenv("SMARTOPS_CLOUD_ADMIN_USERNAME", "cloud-admin")
    configured_password = os.getenv("SMARTOPS_CLOUD_ADMIN_PASSWORD", "")
    if payload.username != configured_username or not configured_password or payload.password != configured_password:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="用户名或密码错误")

    user = session.scalar(select(CloudAdminUser).where(CloudAdminUser.username == configured_username))
    if user is None:
        user = CloudAdminUser(username=configured_username, password_hash=hash_password(configured_password))
        session.add(user)
        session.flush()
    else:
        if not verify_password(user.password_hash, configured_password):
            user.password_hash = hash_password(configured_password)
        user.is_active = True

    session.execute(delete(CloudAuthSession).where(CloudAuthSession.expires_at <= datetime.utcnow()))
    token = new_session_token()
    session.add(
        CloudAuthSession(
            token_hash=hash_session_token(token),
            user_id=user.id,
            expires_at=session_expiry(_session_ttl_hours()),
        )
    )
    session.commit()
    return AuthenticatedCloudUser(user.id, user.username), token


def logout(request: Request, session: Session) -> None:
    token = request.cookies.get(CLOUD_SESSION_COOKIE)
    if token:
        session.execute(delete(CloudAuthSession).where(CloudAuthSession.token_hash == hash_session_token(token)))
        session.commit()


def require_cloud_access(request: Request, session: Session = Depends(get_session)) -> AuthenticatedCloudUser | None:
    if os.getenv("SMARTOPS_AUTH_DISABLED", "0") == "1" or _is_machine_path(request.url.path):
        return None
    current = _current_user(request, session)
    if current is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="请先登录 SmartOps 云授权后台")
    request.state.current_user = current
    return current


def current_user(request: Request, session: Session) -> AuthenticatedCloudUser:
    current = _current_user(request, session)
    if current is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="请先登录 SmartOps 云授权后台")
    return current


def _current_user(request: Request, session: Session) -> AuthenticatedCloudUser | None:
    token = request.cookies.get(CLOUD_SESSION_COOKIE)
    if not token:
        return None
    row = session.execute(
        select(CloudAuthSession, CloudAdminUser)
        .join(CloudAdminUser, CloudAdminUser.id == CloudAuthSession.user_id)
        .where(CloudAuthSession.token_hash == hash_session_token(token), CloudAdminUser.is_active.is_(True))
    ).one_or_none()
    if row is None:
        return None
    auth_session, user = row
    if auth_session.expires_at <= datetime.utcnow():
        session.delete(auth_session)
        session.commit()
        return None
    return AuthenticatedCloudUser(user.id, user.username)


def cookie_settings() -> dict[str, object]:
    return {
        "httponly": True,
        "secure": os.getenv("SMARTOPS_SECURE_COOKIES", "0") == "1",
        "samesite": "strict",
        "max_age": _session_ttl_hours() * 3600,
        "path": "/",
    }


def _session_ttl_hours() -> int:
    try:
        return max(1, int(os.getenv("SMARTOPS_SESSION_TTL_HOURS", "8")))
    except ValueError:
        return 8


def _is_machine_path(path: str) -> bool:
    return (
        path in {"/health", "/api/auth/login", "/api/cloud/installations/activate", "/api/cloud/ai/analyze", "/v1/responses"}
        or (path.startswith("/api/cloud/installations/") and path.endswith("/heartbeat"))
    )
