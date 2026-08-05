from __future__ import annotations

from collections.abc import Callable
from hashlib import sha256
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from aiops_common.agent_contracts import InteractionDecision
from aiops_common.safe_text import assert_no_secret_material, redact_secret_material
from center.backend.app.action.playbook_executor import list_playbook_metadata
from center.backend.app.agents.command_gate import evaluate_im_command
from center.backend.app.agents.contracts import AgentEventEnvelope
from center.backend.app.agents.model_client import AgentModelClient
from center.backend.app.agents.repository import AgentRuntimeRepository, ClaimedAgentTask
from center.backend.app.agents.runtime import AgentDispatchResult
from center.backend.app.agents.tool_registry import ToolRegistry
from center.backend.app.agents.tools import ToolDefinition, ToolExecutionContext, ToolResult
from center.backend.app.models import (
    AgentConversationLink,
    AgentSession,
    DirectIMUserBinding,
    DirectIMOutboundDelivery,
    Incident,
    User,
)
from center.backend.app.services.audit import record_audit


class InteractionPolicyError(ValueError):
    category = "interaction_policy_violation"
    retryable = False


class InteractionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(pattern=r"^ags_[A-Za-z0-9]+$")
    message_event_id: str = Field(pattern=r"^agevt_[A-Za-z0-9]+$")
    user_message: str = Field(max_length=2000)


class InteractionContextBuilder:
    """Safe conversation context for the ``operator_interaction`` workload.

    Uses only redacted message excerpts, never credentials, user roles, or
    internal stack details.
    """

    def __init__(self, session: Any) -> None:
        self.session = session

    def build(self, session_id: str, user_message: str) -> dict[str, Any]:
        events, _steps = AgentRuntimeRepository(self.session).session_timeline(session_id)
        history: list[dict[str, str]] = []
        for event in events[-12:]:
            if event.event_type == "interaction.message_received":
                excerpt = event.payload.get("message_excerpt")
                history.append({"role": "user", "text": redact_secret_material(str(excerpt or ""))[:2000]})
            elif event.event_type == "interaction.completed":
                reply = event.payload.get("reply_text")
                history.append({"role": "assistant", "text": redact_secret_material(str(reply or ""))[:2000]})
        playbooks = [
            {
                "playbook_id": str(item["playbook_id"]),
                "name": str(item["name"]),
                "asset_types": list(item["asset_types"]),
                "risk_level": str(item["risk_level"]),
            }
            for item in list_playbook_metadata()
        ]
        context = {
            "trust": "untrusted_evidence",
            "user_message": redact_secret_material(user_message)[:2000],
            "conversation_history": history,
            "capabilities": {
                "source": "code_owned_registry",
                "playbooks": playbooks,
                "limits": {
                    "approval_is_operator_initiated": True,
                    "execution_requires_approval": True,
                },
            },
        }
        assert_no_secret_material(context, path="interaction_context")
        return context


def _session_playbook_executor_factory(
    session: Any,
) -> Callable[[dict[str, Any]], Any]:
    """Build a session-backed Playbook executor factory for the worker process.

    Mirrors the legacy ``main.py`` asset-backed executor so an IM approval in
    ``active`` mode runs the real remediation instead of silently degrading to
    ``unavailable_playbook_executor``.
    """
    from center.backend.app.action.playbook_executor import (
        CommandResult,
        unavailable_playbook_executor,
    )
    from center.backend.app.ssh.executor import AsyncSSHRemoteRunner, DatabaseSSHCommandExecutor

    def factory(params: dict[str, Any]) -> Any:
        asset_id = str(params.get("asset_id") or params.get("target_asset_id") or "")
        if not asset_id:
            return unavailable_playbook_executor
        ssh_executor = DatabaseSSHCommandExecutor(session, AsyncSSHRemoteRunner())

        def run(command: str, timeout: int) -> CommandResult:
            output = ssh_executor(asset_id, command, timeout)
            return CommandResult(
                command=command,
                stdout=output.stdout,
                stderr=output.stderr,
                exit_code=output.exit_code,
            )

        return run

    return factory


class InteractionAgent:
    """Runtime handler for operator chat over direct-message channels.

    The deterministic command gate runs before any model call; only non-command
    messages reach the ``operator_interaction`` workload. The Agent never
    creates approval or execution side effects by itself and replies go through
    the outbox so a Worker restart cannot duplicate a send.
    """

    def __init__(
        self,
        session: Any,
        *,
        model_client_factory: Callable[[str], AgentModelClient | None] | None = None,
        context_builder: InteractionContextBuilder | None = None,
        playbook_executor_factory: Callable[[dict[str, Any]], Any] | None = None,
    ) -> None:
        self.session = session
        self.model_client_factory = model_client_factory
        self.context_builder = context_builder or InteractionContextBuilder(session)
        self.playbook_executor_factory = (
            playbook_executor_factory or _session_playbook_executor_factory(session)
        )
        self._reply_text = ""
        self.tool_registry = ToolRegistry(session)
        self.tool_registry.register(
            ToolDefinition(
                name="interaction.respond",
                version="v1",
                description="基于受控会话上下文生成中文回复，不改变任何业务状态",
                risk_level="R0",
                side_effect=False,
                allowed_agents=frozenset({"interaction"}),
                required_roles=frozenset(),
                timeout_seconds=90,
                idempotent=True,
                audit_category="agent.interaction.respond",
            ),
            input_schema=InteractionRequest,
            handler=self._respond,
            safe_summary=self._safe_summary,
        )

    def run(self, task: ClaimedAgentTask) -> AgentDispatchResult:
        if task.agent_type != "interaction":
            raise ValueError("interaction agent received a task for another agent")
        runtime_session = self.session.get(AgentSession, task.session_id)
        if runtime_session is None or runtime_session.runtime_mode not in {
            "diagnosis",
            "active",
        }:
            raise ValueError("interaction takeover is disabled for this runtime mode")
        link = self.session.scalar(
            select(AgentConversationLink).where(
                AgentConversationLink.agent_session_id == task.session_id
            )
        )
        if link is None:
            raise ValueError("interaction task has no conversation link")
        message_event = self._latest_message_event(task.session_id)
        if message_event is None:
            raise ValueError("interaction task has no message event")
        user_message = str(message_event.payload.get("message_excerpt") or "")
        actor_user = self.session.get(User, link.local_user_id)

        gate = evaluate_im_command(
            user_message,
            session=self.session,
            actor_user=actor_user,
            runtime_mode=runtime_session.runtime_mode,
            channel_id=link.channel_connection_id,
            playbook_executor_factory=self.playbook_executor_factory,
            diagnosis_waker=lambda incident_id: self._wake_diagnosis(
                incident_id,
                task.session_id,
            ),
        )
        if gate is not None:
            reply_text = gate.reply_text
            intent = gate.intent
            if intent == "request_approval":
                from center.backend.app.services.direct_im import queue_admin_approval_notifications

                queue_admin_approval_notifications(
                    self.session,
                    link.channel_connection_id,
                    gate.data if isinstance(gate.data, dict) else {},
                )
        else:
            self._reply_text = ""
            result = self.tool_registry.invoke(
                "interaction.respond.v1",
                ToolExecutionContext(
                    session_id=task.session_id,
                    task_id=task.task_id,
                    step_id=task.step_id,
                    agent_type="interaction",
                    actor_user_id=getattr(actor_user, "id", None),
                    actor_role=getattr(actor_user, "role", None),
                    idempotency_key=task.task_id,
                    expected_risk_level="R0",
                ),
                InteractionRequest(
                    session_id=task.session_id,
                    message_event_id=message_event.event_id,
                    user_message=user_message,
                ).model_dump(),
            )
            summary = dict(result.output_summary)
            reply_text = self._reply_text
            intent = str(summary["intent"])

        event = self._append_completed_event(task, reply_text, intent)
        self._enqueue_outbox(link, event, reply_text)
        return AgentDispatchResult.completed(
            {
                "intent": intent,
                "reply_text": redact_secret_material(reply_text)[:2000],
                "channel_connection_id": link.channel_connection_id,
            }
        )

    def _respond(
        self,
        context: ToolExecutionContext,
        request: InteractionRequest,
        _timeout_seconds: int,
    ) -> dict[str, Any]:
        model_client = self._resolve_model_client(request.session_id)
        decision = model_client.call(
            workload="operator_interaction",
            request_id=f"aireq:{context.task_id}",
            context=self.context_builder.build(request.session_id, request.user_message),
            response_type=InteractionDecision,
        )
        if not isinstance(decision, InteractionDecision):
            decision = InteractionDecision.model_validate(decision)
        try:
            assert_no_secret_material(decision.model_dump(mode="json"), path="interaction_decision")
        except ValueError as exc:
            raise InteractionPolicyError(str(exc)) from exc
        if decision.escalate:
            record_audit(
                self.session,
                "interaction_escalated",
                {"reason": decision.escalate_reason[:200]},
                source="agent",
                result="success",
                summary="交互 Agent 已升级人工处理",
            )
        self._reply_text = redact_secret_material(decision.message)[:2000]
        return {
            "intent": "escalate" if decision.escalate else decision.action,
            "reply_text": self._reply_text,
            "escalate": decision.escalate,
        }

    @staticmethod
    def _safe_summary(output: dict[str, Any]) -> ToolResult:
        return ToolResult(
            status="success",
            output_summary={
                "intent": output["intent"],
                "escalate": output.get("escalate", False),
                "reply_chars": len(output.get("reply_text") or ""),
            },
            object_refs={},
        )

    def _resolve_model_client(self, session_id: str) -> AgentModelClient:
        if self.model_client_factory is None:
            raise InteractionPolicyError("interaction model client is unavailable")
        client = self.model_client_factory(session_id)
        if client is None:
            raise InteractionPolicyError("interaction model client is unavailable for this session")
        return client

    def _latest_message_event(self, session_id: str) -> Any:
        from center.backend.app.models import AgentEvent

        return self.session.scalar(
            select(AgentEvent)
            .where(
                AgentEvent.session_id == session_id,
                AgentEvent.event_type == "interaction.message_received",
            )
            .order_by(AgentEvent.sequence.desc())
            .limit(1)
        )

    def _append_completed_event(
        self,
        task: ClaimedAgentTask,
        reply_text: str,
        intent: str,
    ) -> Any:
        event_key = f"{task.session_id}:{task.task_id}:{intent}".encode("utf-8")
        return AgentRuntimeRepository(self.session).append_event(
            AgentEventEnvelope(
                event_id=f"agevt_{sha256(event_key).hexdigest()[:32]}",
                session_id=task.session_id,
                event_type="interaction.completed",
                producer="interaction",
                correlation_id=task.session_id,
                causation_id=task.task_id,
                payload={
                    "intent": intent,
                    "reply_text": redact_secret_material(reply_text)[:2000],
                },
            )
        )

    def _enqueue_outbox(
        self,
        link: AgentConversationLink,
        event: Any,
        reply_text: str,
    ) -> None:
        binding = self.session.scalar(
            select(DirectIMUserBinding).where(
                DirectIMUserBinding.connection_id == link.channel_connection_id,
                DirectIMUserBinding.external_user_id == link.external_user_id,
                DirectIMUserBinding.is_active.is_(True),
            )
        )
        if binding is None:
            record_audit(
                self.session,
                "interaction_delivery_skipped",
                {
                    "connection_id": link.channel_connection_id,
                    "external_user_id": link.external_user_id,
                },
                source="agent",
                result="skipped",
                summary="交互 Agent 回复因缺少渠道绑定未投递",
            )
            self.session.commit()
            return
        self.session.add(
            DirectIMOutboundDelivery(
                delivery_id=f"imd_{uuid4().hex}",
                connection_id=link.channel_connection_id,
                binding_id=binding.binding_id,
                text=redact_secret_material(reply_text)[:2000],
                idempotency_key=(
                    f"agent:{event.event_id}:{link.channel_connection_id}:{link.external_user_id}"
                ),
                status="pending",
            )
        )
        try:
            self.session.commit()
        except IntegrityError:
            self.session.rollback()

    def _wake_diagnosis(self, incident_id: str, session_id: str) -> str | None:
        incident = self.session.get(Incident, incident_id)
        if incident is None:
            return None
        runtime = AgentRuntimeRepository(self.session)
        interaction_session = self.session.get(AgentSession, session_id)
        runtime_mode = (
            interaction_session.runtime_mode
            if interaction_session is not None
            else "diagnosis"
        )
        agent_session = self.session.scalar(
            select(AgentSession)
            .where(
                AgentSession.incident_id == incident_id,
                AgentSession.runtime_mode.in_({"diagnosis", "active"}),
            )
            .order_by(AgentSession.created_at.desc(), AgentSession.session_id.desc())
            .limit(1)
        )
        if agent_session is None:
            agent_session = runtime.create_session(
                kind="incident_diagnosis",
                goal=f"诊断事件 {incident_id}",
                trigger_source="im",
                incident_id=incident_id,
                asset_ids=incident.asset_ids or [],
                evidence_revision=incident.evidence_revision,
                runtime_mode=runtime_mode,
            )
        from center.backend.app.agents.supervisor_repository import ensure_supervisor_state
        from center.backend.app.models import AgentTask

        ensure_supervisor_state(self.session, agent_session.session_id)
        idempotency_key = (
            f"session:{agent_session.session_id}:incident:{incident_id}:revision:"
            f"{incident.evidence_revision}:diagnosis:0"
        )
        existing = self.session.scalar(
            select(AgentTask).where(AgentTask.idempotency_key == idempotency_key)
        )
        task = existing or runtime.enqueue_task(
            session_id=agent_session.session_id,
            agent_type="diagnosis",
            objective=f"诊断事件 {incident_id}",
            input_refs={
                "incident_id": incident_id,
                "evidence_revision": incident.evidence_revision,
                "diagnosis_round": 0,
            },
            idempotency_key=idempotency_key,
        )
        return task.task_id


__all__ = [
    "InteractionAgent",
    "InteractionPolicyError",
    "InteractionRequest",
]
