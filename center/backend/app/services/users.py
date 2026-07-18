from __future__ import annotations

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from aiops_common.auth import hash_password
from center.backend.app.auth.service import ROLE_LABELS, AuthenticatedCenterUser, is_builtin_username
from center.backend.app.models import AuthSession, User
from center.backend.app.services.audit import record_audit


class UserManagementError(ValueError):
    def __init__(self, detail: str, status_code: int = 400) -> None:
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code


def user_to_dict(user: User, current_user_id: int) -> dict[str, object]:
    return {
        "id": user.id,
        "username": user.username,
        "role": user.role,
        "role_label": ROLE_LABELS[user.role],
        "is_active": user.is_active,
        "is_builtin": is_builtin_username(user.username),
        "is_current": user.id == current_user_id,
        "created_at": user.created_at.isoformat(),
    }


class UserRepository:
    def __init__(self, session: Session, actor: AuthenticatedCenterUser) -> None:
        self.session = session
        self.actor = actor

    def list(self) -> list[User]:
        return list(self.session.scalars(select(User).order_by(User.created_at, User.id)))

    def create(self, *, username: str, password: str, role: str) -> User:
        if self.session.scalar(select(User).where(User.username == username)) is not None:
            raise UserManagementError("用户名已存在", 409)
        user = User(username=username, password_hash=hash_password(password), role=role, is_active=True)
        self.session.add(user)
        self.session.flush()
        record_audit(
            self.session,
            "user_created",
            {"user_id": user.id, "role": role, "is_active": True},
            action="user.create",
            object_type="user",
            object_id=str(user.id),
            result="success",
            risk_level="medium",
            summary=f"新增用户 {username}",
        )
        self.session.commit()
        return user

    def update(self, user_id: int, *, role: str | None, is_active: bool | None) -> User:
        user = self._get(user_id)
        role_changed = role is not None and role != user.role
        active_changed = is_active is not None and is_active != user.is_active
        if not role_changed and not active_changed:
            return user
        if user.id == self.actor.id and (role_changed or is_active is False):
            raise UserManagementError("不能修改当前登录账号的角色或停用状态", 409)
        if user.role == "system_admin" and user.is_active:
            removes_admin = (role_changed and role != "system_admin") or is_active is False
            if removes_admin:
                self._ensure_another_active_admin(user.id)
        if role is not None:
            user.role = role
        if is_active is not None:
            user.is_active = is_active
        self._revoke_sessions(user.id)
        record_audit(
            self.session,
            "user_updated",
            {"user_id": user.id, "role": user.role, "is_active": user.is_active},
            action="user.update",
            object_type="user",
            object_id=str(user.id),
            result="success",
            risk_level="high" if role_changed else "medium",
            summary=f"更新用户 {user.username}",
        )
        self.session.commit()
        return user

    def reset_password(self, user_id: int, password: str) -> User:
        user = self._get(user_id)
        user.password_hash = hash_password(password)
        self._revoke_sessions(user.id)
        record_audit(
            self.session,
            "user_password_reset",
            {"user_id": user.id},
            action="user.password_reset",
            object_type="user",
            object_id=str(user.id),
            result="success",
            risk_level="high",
            summary=f"重置用户 {user.username} 的密码",
        )
        self.session.commit()
        return user

    def delete(self, user_id: int) -> None:
        user = self._get(user_id)
        if user.id == self.actor.id:
            raise UserManagementError("不能删除当前登录账号", 409)
        if is_builtin_username(user.username):
            raise UserManagementError("初始内置账号不能删除，可以停用运维人员账号", 409)
        if user.role == "system_admin" and user.is_active:
            self._ensure_another_active_admin(user.id)
        username = user.username
        self._revoke_sessions(user.id)
        self.session.delete(user)
        record_audit(
            self.session,
            "user_deleted",
            {"user_id": user_id},
            action="user.delete",
            object_type="user",
            object_id=str(user_id),
            result="success",
            risk_level="high",
            summary=f"删除用户 {username}",
        )
        self.session.commit()

    def _get(self, user_id: int) -> User:
        user = self.session.get(User, user_id)
        if user is None:
            raise UserManagementError("用户不存在", 404)
        if user.role not in ROLE_LABELS:
            raise UserManagementError("用户角色无效", 409)
        return user

    def _ensure_another_active_admin(self, user_id: int) -> None:
        count = self.session.scalar(
            select(func.count()).select_from(User).where(
                User.role == "system_admin", User.is_active.is_(True), User.id != user_id
            )
        )
        if not count:
            raise UserManagementError("系统必须至少保留一个启用的系统管理员", 409)

    def _revoke_sessions(self, user_id: int) -> None:
        self.session.execute(delete(AuthSession).where(AuthSession.user_id == user_id))
