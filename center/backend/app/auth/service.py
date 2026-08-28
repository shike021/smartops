from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime

from fastapi import Depends, HTTPException, Request, status
from pydantic import BaseModel
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from aiops_common.auth import hash_password, hash_session_token, new_session_token, session_expiry, verify_password
from center.backend.app.audit.context import set_authenticated_actor
from center.backend.app.db.session import get_session
from center.backend.app.models import AuthSession, User


CENTER_SESSION_COOKIE = "smartops_center_session"
ROLE_LABELS = {"system_admin": "系统管理员", "operations_user": "运维人员"}
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
_PUBLIC_PATHS = {
    "/health",
    "/api/auth/login",
    "/api/license/activate",
    "/api/license/activate-key",
    "/api/internal/im/direct-messages",
    "/api/internal/codex-mcp",
    "/api/internal/codex-cloud/v1/responses",
}
_OPERATIONS_WRITE_PREFIXES = (
    "/api/assets",
    "/api/asset-platforms",
    "/api/asset-nodes",
    "/api/collection/jobs",
)


class LoginRequest(BaseModel):
    username: str
    password: str


@dataclass(frozen=True)
class AuthenticatedCenterUser:
    id: int
    username: str
    role: str

    def response(self) -> dict[str, str]:
        return {"username": self.username, "role": self.role, "role_label": ROLE_LABELS[self.role]}


def authenticate(payload: LoginRequest, session: Session) -> tuple[AuthenticatedCenterUser, str]:
    _bootstrap_configured_accounts(session)
    user = session.scalar(select(User).where(User.username == payload.username))
    if user is None or not user.is_active or not verify_password(user.password_hash, payload.password):
        session.rollback()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="用户名或密码错误")

    session.execute(delete(AuthSession).where(AuthSession.expires_at <= datetime.utcnow()))
    token = new_session_token()
    session.add(
        AuthSession(
            token_hash=hash_session_token(token),
            user_id=user.id,
            expires_at=session_expiry(_session_ttl_hours()),
        )
    )
    session.commit()
    return AuthenticatedCenterUser(user.id, user.username, user.role), token


def logout(request: Request, session: Session) -> None:
    token = request.cookies.get(CENTER_SESSION_COOKIE)
    if token:
        session.execute(delete(AuthSession).where(AuthSession.token_hash == hash_session_token(token)))
        session.commit()


def require_center_access(request: Request, session: Session = Depends(get_session)) -> AuthenticatedCenterUser | None:
    if os.getenv("SMARTOPS_AUTH_DISABLED", "0") == "1" or _is_public_path(request.url.path):
        return None
    current = _current_user(request, session)
    if current is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="请先登录 SmartOps 本地中心")
    if current.role == "operations_user" and not _operations_access_allowed(request.method, request.url.path):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="当前账号为运维人员，无权执行系统管理或审批操作",
        )
    request.state.current_user = current
    set_authenticated_actor(current.id, current.username, current.role)
    return current


def current_user(request: Request, session: Session) -> AuthenticatedCenterUser:
    current = _current_user(request, session)
    if current is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="请先登录 SmartOps 本地中心")
    return current


def require_system_admin(
    request: Request,
    session: Session = Depends(get_session),
) -> AuthenticatedCenterUser:
    actor = current_user(request, session)
    if actor.role != "system_admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="当前账号无权执行 Agent Runtime 管理操作",
        )
    return actor


def _current_user(request: Request, session: Session) -> AuthenticatedCenterUser | None:
    token = request.cookies.get(CENTER_SESSION_COOKIE)
    if not token:
        return None
    row = session.execute(
        select(AuthSession, User)
        .join(User, User.id == AuthSession.user_id)
        .where(AuthSession.token_hash == hash_session_token(token), User.is_active.is_(True))
    ).one_or_none()
    if row is None:
        return None
    auth_session, user = row
    if auth_session.expires_at <= datetime.utcnow():
        session.delete(auth_session)
        session.commit()
        return None
    if user.role not in ROLE_LABELS:
        return None
    return AuthenticatedCenterUser(user.id, user.username, user.role)


def cookie_settings() -> dict[str, object]:
    return {
        "httponly": True,
        "secure": os.getenv("SMARTOPS_SECURE_COOKIES", "0") == "1",
        "samesite": "strict",
        "max_age": _session_ttl_hours() * 3600,
        "path": "/",
    }


def _configured_accounts() -> dict[str, tuple[str, str]]:
    accounts = {
        os.getenv("SMARTOPS_CENTER_ADMIN_USERNAME", "admin"): (
            "system_admin",
            os.getenv("SMARTOPS_CENTER_ADMIN_PASSWORD", ""),
        )
    }
    operator_username = os.getenv("SMARTOPS_CENTER_OPERATOR_USERNAME") or os.getenv(
        "SMARTOPS_CENTER_AUDITOR_USERNAME", "operator"
    )
    operator_password = os.getenv("SMARTOPS_CENTER_OPERATOR_PASSWORD") or os.getenv(
        "SMARTOPS_CENTER_AUDITOR_PASSWORD", ""
    )
    if operator_password:
        accounts[operator_username] = ("operations_user", operator_password)
    return accounts


def _operations_access_allowed(method: str, path: str) -> bool:
    if path == "/api/auth/logout":
        return True
    if path.startswith("/api/users"):
        return False
    if method in _SAFE_METHODS:
        return True
    if path.startswith(_OPERATIONS_WRITE_PREFIXES):
        return True
    if path.startswith("/api/incidents/") and path.endswith(("/analyze", "/approval-requests")):
        return method == "POST"
    if path == "/api/reports/weekly/run":
        return method == "POST"
    return False


def is_builtin_username(username: str) -> bool:
    return username in _configured_accounts()


def _bootstrap_configured_accounts(session: Session) -> None:
    if session.scalar(select(func.count()).select_from(User)):
        return
    for username, (role, password) in _configured_accounts().items():
        if password:
            session.add(User(username=username, password_hash=hash_password(password), role=role, is_active=True))
    session.flush()


def _session_ttl_hours() -> int:
    try:
        return max(1, int(os.getenv("SMARTOPS_SESSION_TTL_HOURS", "8")))
    except ValueError:
        return 8


def _is_public_path(path: str) -> bool:
    return path in _PUBLIC_PATHS or path.startswith("/api/public/approvals/")
