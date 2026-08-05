from __future__ import annotations

from datetime import datetime, timedelta
from hashlib import sha256
import json
import secrets
from typing import Any
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from aiops_common.secret_envelope import open_secret, seal_secret
from aiops_common.safe_text import redact_secret_material

from center.backend.app.audit.context import set_authenticated_actor, set_request_source
from center.backend.app.auth.service import AuthenticatedCenterUser
from center.backend.app.models import (
    AgentConversationLink,
    DirectIMConnection,
    DirectIMMessageReceipt,
    DirectIMOutboundDelivery,
    DirectIMUserBinding,
    User,
)
from center.backend.app.schemas import DirectIMBindingCreate, DirectIMConnectionCreate, DirectIMConnectionUpdate, DirectIMInboundMessage, IMCommandRequest
from center.backend.app.services.audit import record_audit
from center.backend.app.services.im_commands import PlaybookExecutorFactory, handle_im_command
from center.backend.app.im.wechat_ilink import WeChatILinkError, begin_qr_login, poll_qr_login


class DirectIMError(ValueError):
    pass


class DirectIMRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def list_connections(self) -> list[DirectIMConnection]:
        return list(self.session.scalars(select(DirectIMConnection).order_by(DirectIMConnection.connection_id)))

    def get_connection(self, connection_id: str) -> DirectIMConnection | None:
        return self.session.get(DirectIMConnection, connection_id)

    def create_connection(self, payload: DirectIMConnectionCreate) -> DirectIMConnection:
        self._validate_connection_config(payload.platform, payload.config)
        connection = DirectIMConnection(
            connection_id=self._next_id(DirectIMConnection, "imc_"),
            platform=payload.platform,
            name=payload.name.strip(),
            config_encrypted=_seal_config(payload.config) if payload.config else None,
            enabled=payload.enabled,
            status="configured" if payload.platform == "qq" and payload.config else "pending",
        )
        self.session.add(connection)
        record_audit(self.session, "direct_im_connection_created", {"connection_id": connection.connection_id, "channel_type": connection.platform, "enabled": connection.enabled}, source="im")
        self.session.commit()
        self.session.refresh(connection)
        return connection

    def update_connection(self, connection_id: str, payload: DirectIMConnectionUpdate) -> DirectIMConnection | None:
        connection = self.get_connection(connection_id)
        if connection is None:
            return None
        if payload.name is not None:
            connection.name = payload.name.strip()
        if payload.config is not None:
            self._validate_connection_config(connection.platform, payload.config)
            connection.config_encrypted = _seal_config(payload.config) if payload.config else None
            connection.status = "configured" if connection.platform == "qq" and payload.config else "pending"
        if payload.enabled is not None:
            connection.enabled = payload.enabled
        record_audit(self.session, "direct_im_connection_updated", {"connection_id": connection.connection_id, "channel_type": connection.platform, "enabled": connection.enabled}, source="im")
        self.session.commit()
        self.session.refresh(connection)
        return connection

    def delete_connection(self, connection_id: str) -> bool:
        connection = self.get_connection(connection_id)
        if connection is None:
            return False
        self.session.delete(connection)
        record_audit(self.session, "direct_im_connection_deleted", {"connection_id": connection_id, "channel_type": connection.platform}, source="im")
        self.session.commit()
        return True

    def list_bindings(self, connection_id: str | None = None) -> list[DirectIMUserBinding]:
        query = select(DirectIMUserBinding).order_by(DirectIMUserBinding.binding_id)
        if connection_id:
            query = query.where(DirectIMUserBinding.connection_id == connection_id)
        return list(self.session.scalars(query))

    def create_binding(self, payload: DirectIMBindingCreate) -> tuple[DirectIMUserBinding, str]:
        connection = self.get_connection(payload.connection_id)
        if connection is None:
            raise DirectIMError("消息连接不存在")
        user = self.session.get(User, payload.user_id)
        if user is None or not user.is_active:
            raise DirectIMError("SmartOps 用户不存在或已停用")
        binding = self.session.scalar(
            select(DirectIMUserBinding).where(
                DirectIMUserBinding.connection_id == payload.connection_id,
                DirectIMUserBinding.user_id == payload.user_id,
            )
        )
        code = _new_bind_code()
        now = datetime.utcnow()
        if binding is None:
            binding = DirectIMUserBinding(
                binding_id=self._next_id(DirectIMUserBinding, "imb_"),
                connection_id=payload.connection_id,
                user_id=payload.user_id,
                bind_code_hash=_hash_code(code),
                code_expires_at=now + timedelta(minutes=15),
            )
            self.session.add(binding)
        else:
            binding.external_user_id = None
            binding.external_display_name = None
            binding.activated_at = None
            binding.bind_code_hash = _hash_code(code)
            binding.code_expires_at = now + timedelta(minutes=15)
            binding.is_active = True
        record_audit(self.session, "direct_im_binding_code_created", {"connection_id": binding.connection_id, "binding_id": binding.binding_id, "user_id": binding.user_id}, source="im")
        self.session.commit()
        self.session.refresh(binding)
        return binding, code

    def deactivate_binding(self, binding_id: str) -> bool:
        binding = self.session.get(DirectIMUserBinding, binding_id)
        if binding is None:
            return False
        binding.is_active = False
        record_audit(self.session, "direct_im_binding_deactivated", {"connection_id": binding.connection_id, "binding_id": binding.binding_id, "user_id": binding.user_id}, source="im")
        self.session.commit()
        return True

    def begin_wechat_qr_login(self, connection_id: str) -> dict[str, Any]:
        connection = self.get_connection(connection_id)
        if connection is None or connection.platform != "wechat":
            raise DirectIMError("微信消息连接不存在")
        try:
            qr = begin_qr_login()
        except WeChatILinkError as exc:
            raise DirectIMError(str(exc)) from exc
        connection.config_encrypted = _seal_config({"qr_ticket": qr["qrcode"]})
        connection.status = "awaiting_qr_scan"
        connection.last_error = None
        self.session.commit()
        return qr

    def poll_wechat_qr_login(self, connection_id: str) -> dict[str, Any]:
        connection = self.get_connection(connection_id)
        if connection is None or connection.platform != "wechat" or not connection.config_encrypted:
            raise DirectIMError("没有等待扫码的微信消息连接")
        ticket = open_direct_im_config(connection).get("qr_ticket")
        if not ticket:
            raise DirectIMError("请先发起微信扫码")
        try:
            state, config = poll_qr_login(ticket)
        except WeChatILinkError as exc:
            raise DirectIMError(str(exc)) from exc
        if state == "connected" and config:
            connection.config_encrypted = _seal_config(config)
            connection.status = "configured"
            connection.last_error = None
        elif state == "expired":
            connection.config_encrypted = None
            connection.status = "qr_expired"
        self.session.commit()
        return {"status": connection.status, "connected": state == "connected"}

    def handle_inbound(
        self,
        payload: DirectIMInboundMessage,
        *,
        ai_provider: Any = None,
        playbook_executor_factory: PlaybookExecutorFactory | None = None,
        agent_enqueue: Any = None,
    ) -> dict[str, Any]:
        connection = self.get_connection(payload.connection_id)
        if connection is None or not connection.enabled:
            raise DirectIMError("消息连接不存在或未启用")
        receipt = self.session.scalar(
            select(DirectIMMessageReceipt).where(
                DirectIMMessageReceipt.connection_id == payload.connection_id,
                DirectIMMessageReceipt.event_id == payload.event_id,
            )
        )
        if receipt is not None:
            return {**receipt.response_payload, "duplicate": True}

        response = self._bind_or_dispatch(
            connection,
            payload,
            ai_provider,
            playbook_executor_factory,
            agent_enqueue=agent_enqueue,
        )
        if response.get("intent") == "task_accepted":
            task_id = (response.get("data") or {}).get("task_id")
            if task_id and agent_enqueue is not None:
                agent_enqueue(str(task_id))
        self._queue_approval_notifications(connection, response)
        self.session.add(
            DirectIMMessageReceipt(
                receipt_id=self._next_id(DirectIMMessageReceipt, "imr_"),
                connection_id=connection.connection_id,
                event_id=payload.event_id,
                sender_id=payload.sender_id,
                response_payload=response,
            )
        )
        self.session.commit()
        return response

    def _bind_or_dispatch(
        self,
        connection: DirectIMConnection,
        payload: DirectIMInboundMessage,
        ai_provider: Any,
        playbook_executor_factory: PlaybookExecutorFactory | None,
        *,
        agent_enqueue: Any = None,
    ) -> dict[str, Any]:
        binding = self.session.scalar(
            select(DirectIMUserBinding).where(
                DirectIMUserBinding.connection_id == connection.connection_id,
                DirectIMUserBinding.external_user_id == payload.sender_id,
                DirectIMUserBinding.is_active.is_(True),
            )
        )
        if binding is None:
            code = _parse_bind_code(payload.text)
            if not code:
                return {"intent": "binding_required", "reply_text": "请先在 SmartOps 本地中心获取绑定口令，并发送“绑定 口令”。", "data": {}}
            binding = self.session.scalar(
                select(DirectIMUserBinding).where(
                    DirectIMUserBinding.connection_id == connection.connection_id,
                    DirectIMUserBinding.bind_code_hash == _hash_code(code),
                    DirectIMUserBinding.code_expires_at > datetime.utcnow(),
                    DirectIMUserBinding.is_active.is_(True),
                )
            )
            if binding is None:
                return {"intent": "binding_failed", "reply_text": "绑定口令无效或已过期，请回到 SmartOps 本地中心重新生成。", "data": {}}
            occupied = self.session.scalar(
                select(DirectIMUserBinding.binding_id).where(
                    DirectIMUserBinding.connection_id == connection.connection_id,
                    DirectIMUserBinding.external_user_id == payload.sender_id,
                    DirectIMUserBinding.binding_id != binding.binding_id,
                    DirectIMUserBinding.is_active.is_(True),
                )
            )
            if occupied:
                return {"intent": "binding_failed", "reply_text": "当前聊天账号已绑定其他 SmartOps 用户。", "data": {}}
            binding.external_user_id = payload.sender_id
            binding.external_display_name = payload.sender_name
            binding.activated_at = datetime.utcnow()
            binding.last_seen_at = datetime.utcnow()
            binding.last_context_token_encrypted = seal_secret(payload.context_token) if payload.context_token else None
            record_audit(self.session, "direct_im_user_bound", {"connection_id": connection.connection_id, "binding_id": binding.binding_id, "user_id": binding.user_id}, source="im")
            return {"intent": "binding_success", "reply_text": "已绑定 SmartOps 身份。可发送“查看异常”或“分析 inc_xxx”。", "data": {"binding_id": binding.binding_id}}

        user = self.session.get(User, binding.user_id)
        if user is None or not user.is_active:
            return {"intent": "binding_inactive", "reply_text": "绑定的 SmartOps 用户已停用，请联系系统管理员。", "data": {}}
        binding.last_seen_at = datetime.utcnow()
        if payload.context_token:
            binding.last_context_token_encrypted = seal_secret(payload.context_token)
        from center.backend.app.agents.model_factory import ai_runtime_registration_enabled

        if ai_runtime_registration_enabled(self.session):
            return self._route_agent_conversation(connection, binding, payload)
        actor = AuthenticatedCenterUser(id=user.id, username=user.username, role=user.role)
        set_authenticated_actor(actor.id, actor.username, actor.role)
        set_request_source("im")
        command = IMCommandRequest(
            channel_type=connection.platform,
            channel_id=connection.connection_id,
            conversation_id=payload.conversation_id,
            sender_id=payload.sender_id,
            text=payload.text,
        )
        return handle_im_command(
            self.session,
            command,
            ai_provider=ai_provider,
            playbook_executor_factory=playbook_executor_factory,
            actor=actor,
        )

    def _route_agent_conversation(
        self,
        connection: DirectIMConnection,
        binding: DirectIMUserBinding,
        payload: DirectIMInboundMessage,
    ) -> dict[str, Any]:
        """Route a bound direct message into the Interaction Agent.

        Creates one ``AgentConversationLink`` per channel conversation, appends
        the redacted inbound message event, and enqueues an idempotent
        Interaction Agent task. The synchronous ack is returned immediately;
        the final reply arrives through the outbox.
        """
        from center.backend.app.agents.contracts import AgentEventEnvelope
        from center.backend.app.agents.modes import configured_agent_runtime_mode
        from center.backend.app.agents.repository import AgentRuntimeRepository

        repository = AgentRuntimeRepository(self.session)
        link = self.session.scalar(
            select(AgentConversationLink).where(
                AgentConversationLink.channel_connection_id == connection.connection_id,
                AgentConversationLink.external_user_id == payload.sender_id,
            )
        )
        if link is None:
            runtime_session = repository.create_session(
                kind="operator_conversation",
                goal="处理运维消息",
                trigger_source="im",
                runtime_mode=configured_agent_runtime_mode(),
            )
            link = AgentConversationLink(
                link_id=f"imcl_{uuid4().hex[:20]}",
                channel_connection_id=connection.connection_id,
                external_user_id=payload.sender_id,
                local_user_id=binding.user_id,
                agent_session_id=runtime_session.session_id,
                last_message_at=datetime.utcnow(),
            )
            self.session.add(link)
        link.last_message_at = datetime.utcnow()
        event_id = (
            f"agevt_{sha256(f'{connection.connection_id}:{payload.event_id}'.encode('utf-8')).hexdigest()[:32]}"
        )
        event = repository.append_event(
            AgentEventEnvelope(
                event_id=event_id,
                session_id=link.agent_session_id,
                event_type="interaction.message_received",
                producer="interaction",
                correlation_id=connection.connection_id,
                payload={
                    "message_excerpt": redact_secret_material(payload.text[:2000]),
                    "channel_connection_id": connection.connection_id,
                    "external_user_id": payload.sender_id,
                    "external_message_id": payload.event_id,
                },
            )
        )
        task = repository.enqueue_task(
            session_id=link.agent_session_id,
            agent_type="interaction",
            objective="处理运维消息",
            input_refs={"message_event_id": event.event_id},
            idempotency_key=f"interaction:{connection.connection_id}:{payload.event_id}",
        )
        self.session.commit()
        return {
            "intent": "task_accepted",
            "reply_text": "任务已受理，请稍候。",
            "data": {
                "session_id": link.agent_session_id,
                "task_id": task.task_id,
                "external_message_id": payload.event_id,
            },
        }

    def _queue_approval_notifications(self, connection: DirectIMConnection, response: dict[str, Any]) -> None:
        if response.get("intent") not in {"request_playbook_approval", "request_approval"}:
            return
        approval = response.get("data")
        if not isinstance(approval, dict):
            return
        notified = queue_admin_approval_notifications(self.session, connection.connection_id, approval)
        if notified:
            response["notification_recipients"] = notified

    def _next_id(self, model: type[Any], prefix: str) -> str:
        count = int(self.session.scalar(select(func.count()).select_from(model)) or 0)
        return f"{prefix}{count + 1:06d}"

    @staticmethod
    def _validate_connection_config(platform: str, config: dict[str, str]) -> None:
        if platform == "qq" and config and not {"app_id", "app_secret"}.issubset(config):
            raise DirectIMError("QQ 连接必须同时提供 AppID 和 AppSecret")
        if platform == "wechat" and config:
            raise DirectIMError("微信 iLink 连接通过扫码获取凭据，不能手工填写凭据")


def queue_admin_approval_notifications(
    session: Session,
    connection_id: str,
    approval: dict[str, Any],
) -> int:
    """Enqueue pending-approval outbox deliveries to active system-admin bindings.

    Shared by the legacy IM path and the Interaction Agent so agent-created
    approvals reach admin bindings too. Idempotent per approval+binding; the
    caller commits. Returns the number of newly notified bindings.
    """
    approval_id = approval.get("approval_request_id")
    if not isinstance(approval_id, str) or not approval_id:
        return 0
    bindings = session.execute(
        select(DirectIMUserBinding, User)
        .join(User, User.id == DirectIMUserBinding.user_id)
        .where(
            DirectIMUserBinding.connection_id == connection_id,
            DirectIMUserBinding.is_active.is_(True),
            DirectIMUserBinding.external_user_id.is_not(None),
            User.is_active.is_(True),
            User.role == "system_admin",
        )
    ).all()
    notified = 0
    for binding, _user in bindings:
        key = f"approval:{approval_id}:binding:{binding.binding_id}"
        exists = session.scalar(
            select(DirectIMOutboundDelivery.delivery_id).where(DirectIMOutboundDelivery.idempotency_key == key)
        )
        if exists:
            continue
        session.add(
            DirectIMOutboundDelivery(
                delivery_id=f"imd_{uuid4().hex}",
                connection_id=connection_id,
                binding_id=binding.binding_id,
                text=(
                    f"SmartOps 待审批：{approval_id}\n"
                    f"事件：{approval.get('incident_id', '-') }\n"
                    f"处理：{approval.get('playbook_id', '-') }\n"
                    f"请回复“批准 {approval_id}”或“拒绝 {approval_id}”。"
                ),
                idempotency_key=key,
            )
        )
        notified += 1
    return notified


def direct_im_connection_to_dict(connection: DirectIMConnection) -> dict[str, Any]:
    return {
        "connection_id": connection.connection_id,
        "platform": connection.platform,
        "name": connection.name,
        "enabled": connection.enabled,
        "status": connection.status,
        "has_credentials": bool(connection.config_encrypted),
        "last_error": connection.last_error,
        "created_at": connection.created_at.isoformat(),
        "updated_at": connection.updated_at.isoformat(),
    }


def direct_im_binding_to_dict(binding: DirectIMUserBinding, user: User | None = None) -> dict[str, Any]:
    return {
        "binding_id": binding.binding_id,
        "connection_id": binding.connection_id,
        "user_id": binding.user_id,
        "username": user.username if user else None,
        "role": user.role if user else None,
        "external_user_id": binding.external_user_id,
        "external_display_name": binding.external_display_name,
        "status": "active" if binding.is_active and binding.activated_at else "pending",
        "expires_at": binding.code_expires_at.isoformat(),
        "activated_at": binding.activated_at.isoformat() if binding.activated_at else None,
        "last_seen_at": binding.last_seen_at.isoformat() if binding.last_seen_at else None,
    }


def open_direct_im_config(connection: DirectIMConnection) -> dict[str, str]:
    if not connection.config_encrypted:
        return {}
    return json.loads(open_secret(connection.config_encrypted))


def _seal_config(config: dict[str, str]) -> str:
    return seal_secret(json.dumps(config, ensure_ascii=True, sort_keys=True, separators=(",", ":")))


def _new_bind_code() -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(secrets.choice(alphabet) for _ in range(8))


def _hash_code(code: str) -> str:
    return sha256(code.encode("ascii")).hexdigest()


def _parse_bind_code(text: str) -> str | None:
    parts = text.strip().upper().split()
    return parts[1] if len(parts) == 2 and parts[0] == "绑定" and len(parts[1]) == 8 else None
