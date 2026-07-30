from __future__ import annotations

import os
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from center.backend.app.agents.repository import (
    AgentRuntimeRepository,
    ClaimedAgentTask,
)
from center.backend.app.agents.runtime import AgentDispatchResult
from center.backend.app.agents.tool_registry import ToolExecutionContext, ToolRegistry
from center.backend.app.agents.tools import (
    ToolDefinition,
    ToolResult,
)
from center.backend.app.models import (
    AgentSession,
    ApprovalRequest as ApprovalRequestModel,
)
from center.backend.app.services.audit import record_audit

Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")]


class ApprovalAgentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    incident_id: str = Field(min_length=1, max_length=128)
    playbook_id: str = Field(min_length=1, max_length=128)
    risk_level: Literal["R0", "R1", "R2", "R3"]
    params: dict[str, Any] = Field(default_factory=dict)
    channel_id: str = Field(min_length=1, max_length=128)
    approval_group: str = Field(min_length=1, max_length=128)
    evidence_revision: int = Field(ge=1)
    actor_user_id: int | None = None


class ApprovalAgentResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    outcome: Literal["auto_approved", "pending_approval", "blocked"]
    approval_request_id: str | None = None
    risk_level: str


class ApprovalAgent:
    def __init__(
        self,
        session: Any,
        *,
        public_base_url: str | None = None,
    ) -> None:
        self.session = session
        self.public_base_url = public_base_url or os.getenv(
            "SMARTOPS_PUBLIC_BASE_URL", "http://localhost:8000"
        )
        self.tool_registry = ToolRegistry(session)
        self.tool_registry.register(
            ToolDefinition(
                name="approval.request",
                version="v1",
                description="根据风险等级执行审批策略：R0 自动批准、R1/R2 创建审批等待确认、R3 阻断",
                risk_level="R0",
                side_effect=False,
                allowed_agents=frozenset({"approval"}),
                required_roles=frozenset(),
                timeout_seconds=30,
                idempotent=True,
                audit_category="agent.approval.request",
            ),
            input_schema=ApprovalAgentRequest,
            handler=self._run_approval,
            safe_summary=lambda output: ToolResult(
                status="success",
                output_summary={
                    "outcome": output["outcome"],
                    "approval_request_id": output.get("approval_request_id"),
                    "risk_level": output["risk_level"],
                },
                object_refs=_approval_object_refs(output),
            ),
        )
        self._bind = session.get_bind()

    def run(self, task: ClaimedAgentTask) -> AgentDispatchResult:
        if task.agent_type != "approval":
            raise ValueError("approval agent received a task for another agent")
        runtime_session = self.session.get(AgentSession, task.session_id)
        if runtime_session is None:
            raise ValueError("approval agent session does not exist")
        if runtime_session.runtime_mode not in {"diagnosis", "active"}:
            raise ValueError(
                "approval agent takeover is disabled for this runtime mode"
            )
        result = self.tool_registry.invoke(
            "approval.request.v1",
            ToolExecutionContext(
                session_id=task.session_id,
                task_id=task.task_id,
                step_id=task.step_id,
                agent_type="approval",
                actor_user_id=None,
                actor_role=None,
                idempotency_key=task.task_id,
                expected_risk_level="R0",
            ),
            {
                "incident_id": task.input_refs.get("incident_id", ""),
                "playbook_id": task.input_refs.get("playbook_id", ""),
                "risk_level": task.input_refs.get("risk_level", "R0"),
                "params": task.input_refs.get("params", {}),
                "channel_id": task.input_refs.get("channel_id", ""),
                "approval_group": task.input_refs.get("approval_group", ""),
                "evidence_revision": task.input_refs.get("evidence_revision", 1),
                "actor_user_id": task.input_refs.get("actor_user_id"),
            },
        )
        output_summary = dict(result.output_summary)
        if output_summary.get("outcome") == "pending_approval":
            approval_request_id = output_summary.get("approval_request_id")
            return AgentDispatchResult.waiting_external(
                output_summary,
                after_state_commit=lambda: _deliver_approval_notifications(
                    self._bind,
                    approval_request_id,
                    public_base_url=self.public_base_url,
                ),
            )
        _record_approval_audit(self.session, output_summary, task)
        return AgentDispatchResult.completed(output_summary)

    def _run_approval(
        self,
        _context: ToolExecutionContext,
        request: ApprovalAgentRequest,
        _timeout_seconds: int,
    ) -> dict[str, Any]:
        if request.risk_level == "R0":
            return {
                "outcome": "auto_approved",
                "approval_request_id": None,
                "risk_level": "R0",
            }
        if request.risk_level == "R3":
            return {
                "outcome": "blocked",
                "approval_request_id": None,
                "risk_level": "R3",
            }
        existing = _find_existing_approval(self.session, request)
        if existing is not None:
            return {
                "outcome": "pending_approval",
                "approval_request_id": existing.approval_request_id,
                "risk_level": existing.risk_level,
            }
        approval = _create_approval_record(self.session, request)
        return {
            "outcome": "pending_approval",
            "approval_request_id": approval.approval_request_id,
            "risk_level": approval.risk_level,
        }


def _find_existing_approval(
    session: Any,
    request: ApprovalAgentRequest,
) -> ApprovalRequestModel | None:
    return session.scalar(
        select(ApprovalRequestModel).where(
            ApprovalRequestModel.incident_id == request.incident_id,
            ApprovalRequestModel.playbook_id == request.playbook_id,
            ApprovalRequestModel.status == "pending",
        )
    )


def _create_approval_record(
    session: Any,
    request: ApprovalAgentRequest,
) -> ApprovalRequestModel:
    from center.backend.app.services.incidents import ApprovalRepository
    from center.backend.app.schemas import ApprovalRequestCreate

    repository = ApprovalRepository(session)
    approval_id = repository.next_approval_id()
    payload = ApprovalRequestCreate(
        playbook_id=request.playbook_id,
        risk_level="R1",
        channel_id=request.channel_id,
        approval_group=request.approval_group,
        params=request.params,
    )
    return repository.create(
        approval_id,
        request.incident_id,
        payload,
        requested_by_user_id=request.actor_user_id,
    )


def _deliver_approval_notifications(
    bind: Any,
    approval_request_id: str | None,
    *,
    public_base_url: str,
) -> None:
    if approval_request_id is None:
        return
    Session = sessionmaker(bind=bind, autoflush=False, expire_on_commit=False, future=True)
    with Session() as session:
        try:
            _deliver_approval_notifications_impl(session, approval_request_id, public_base_url)
        except Exception:
            session.rollback()
            record_audit(
                session,
                "im_notification_failed",
                {
                    "approval_request_id": approval_request_id,
                    "error": "agent_notification_delivery_failed",
                },
                source="agent",
                result="failed",
                summary="审批 Agent 通知投递失败",
            )
            session.commit()


def _deliver_approval_notifications_impl(
    session: Session,
    approval_request_id: str,
    public_base_url: str,
) -> None:
    from center.backend.app.state import state
    from center.backend.app.im.webhook import build_approval_message, send_webhook
    from center.backend.app.services.im_channels import (
        IMChannelRepository,
        open_signing_secret,
        open_webhook_url,
    )

    approval = session.get(ApprovalRequestModel, approval_request_id)
    if approval is None:
        return
    token_service = state.approval_tokens()
    approve_token = token_service.issue(
        approval_request_id=approval_request_id,
        action="approve",
        risk_level=approval.risk_level,
        channel_id=approval.channel_id,
        approval_group=approval.approval_group,
    )
    approval_url = f"{public_base_url}/api/public/approvals/{approve_token}"

    channel_repo = IMChannelRepository(session)
    channel = channel_repo.get(approval.channel_id)
    if channel is None or not channel.enabled:
        return
    message = build_approval_message(
        title=f"需要审批：{approval.playbook_id}（事件 {approval.incident_id}）",
        approval_url=approval_url,
        risk_level=approval.risk_level,
    )
    try:
        send_webhook(
            channel.channel_type,
            open_webhook_url(channel.webhook_url_encrypted),
            message,
            signing_secret=open_signing_secret(channel.signing_secret_encrypted),
        )
        record_audit(
            session,
            "im_notification_sent",
            {
                "channel_id": channel.channel_id,
                "channel_type": channel.channel_type,
                "title": message["title"],
            },
            source="agent",
        )
    except Exception as exc:
        record_audit(
            session,
            "im_notification_failed",
            {
                "channel_id": channel.channel_id,
                "channel_type": channel.channel_type,
                "error": str(exc),
            },
            source="agent",
            result="failed",
        )
    session.commit()


def _record_approval_audit(
    session: Any,
    output: dict[str, Any],
    task: ClaimedAgentTask,
) -> None:
    outcome = output.get("outcome")
    approval_request_id = output.get("approval_request_id")
    record_audit(
        session,
        "agent_approval_completed",
        {
            "task_id": task.task_id,
            "session_id": task.session_id,
            "outcome": outcome,
            "approval_request_id": approval_request_id,
            "risk_level": output.get("risk_level"),
        },
        source="agent",
        result="blocked" if outcome == "blocked" else "success",
    )


def _approval_object_refs(output: dict[str, Any]) -> dict[str, str]:
    refs: dict[str, str] = {}
    if output.get("approval_request_id"):
        refs["approval_request_id"] = output["approval_request_id"]
    return refs


def finalize_approval_agent_task(session: Any, approval_request_id: str, status: str) -> None:
    """Finalize a waiting agent task after a human made an approval decision.

    Called from legacy approval endpoints (console / public) when the
    ApprovalRequest has an agent_task_id link.
    """
    approval = session.get(ApprovalRequestModel, approval_request_id)
    if approval is None or approval.agent_task_id is None:
        return
    repository = AgentRuntimeRepository(session)
    succeeded = status == "approved"
    repository.finalize_external_task(
        approval.agent_task_id,
        succeeded=succeeded,
        output_summary={
            "approval_request_id": approval_request_id,
            "status": status,
        },
        finalize_session=True,
    )
