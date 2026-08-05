from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from center.backend.app.action.playbook_executor import (
    PlaybookCommandExecutor,
    execute_playbook,
    unavailable_playbook_executor,
)
from center.backend.app.agents.modes import action_agents_take_over
from center.backend.app.schemas import ApprovalRequestCreate
from center.backend.app.services.im_commands import (
    _action_status_text,
    _extract_id,
    _extract_playbook_id,
    _normalize_text,
    _playbook_params,
)
from center.backend.app.services.incidents import (
    ApprovalEligibilityError,
    ApprovalRepository,
    IncidentRepository,
    approval_to_dict,
    incident_to_dict,
)


@dataclass(frozen=True)
class GateCommand:
    """Deterministic Interaction Agent decision before any model call."""

    intent: str
    reply_text: str
    data: dict[str, Any] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.data is None:
            object.__setattr__(self, "data", {})


GATE_INTENTS = frozenset(
    {
        "approve",
        "reject",
        "cancel",
        "help",
        "list_incidents",
        "analyze_incident",
        "request_approval",
    }
)

PlaybookExecutorFactory = Callable[[dict[str, Any]], PlaybookCommandExecutor]

_HELP_TEXT = "\n".join(
    [
        "我可以帮您处理以下指令：",
        "· 查看异常",
        "· 分析 inc_xxx",
        "· 执行 nginx_config_test inc_xxx",
        "· 批准 apr_xxx / 拒绝 apr_xxx",
        "· 取消 apr_xxx",
        "其他问题我会尽力用中文回答。",
    ]
)


def evaluate_im_command(
    text: str,
    *,
    session: Session,
    actor_user: Any,
    runtime_mode: str,
    channel_id: str,
    incident_repository: IncidentRepository | None = None,
    approval_repository: ApprovalRepository | None = None,
    playbook_executor_factory: PlaybookExecutorFactory | None = None,
    diagnosis_waker: Callable[[str], str | None] | None = None,
) -> GateCommand | None:
    """Return a deterministic command result, or ``None`` to route to the model.

    Identity for approval decisions comes only from ``actor_user`` (resolved
    from the ``AgentConversationLink.local_user_id`` by the caller). Sensitive
    commands additionally require effective ``active`` mode. No command here
    bypasses the Approval Agent or risk policy.
    """
    normalized = _normalize_text(text)
    if "查看异常" in normalized or normalized == "异常":
        return _list_incidents(incident_repository or IncidentRepository(session))
    if normalized.startswith("分析") or normalized.startswith("给出修改建议"):
        return _analyze_incident(normalized, runtime_mode, diagnosis_waker)
    if normalized.startswith("执行"):
        return _request_approval(
            session,
            normalized,
            actor_user,
            runtime_mode,
            channel_id,
            incident_repository,
            approval_repository,
        )
    if normalized.startswith("批准"):
        return _decide_approval(
            session,
            normalized,
            "approved",
            actor_user,
            runtime_mode,
            channel_id,
            approval_repository,
            playbook_executor_factory,
        )
    if normalized.startswith("拒绝"):
        return _decide_approval(
            session,
            normalized,
            "rejected",
            actor_user,
            runtime_mode,
            channel_id,
            approval_repository,
            playbook_executor_factory,
        )
    if normalized.startswith("取消"):
        return _cancel_approval(
            normalized,
            actor_user,
            runtime_mode,
            approval_repository or ApprovalRepository(session),
        )
    if normalized.startswith("帮助") or normalized in {"帮助", "help"}:
        return GateCommand(intent="help", reply_text=_HELP_TEXT, data={})
    return None


def _list_incidents(repository: IncidentRepository) -> GateCommand:
    incidents = [incident for incident in repository.list() if incident.status == "open"]
    if not incidents:
        return GateCommand(intent="list_incidents", reply_text="当前没有未处理异常。", data={"items": []})
    lines = ["发现未处理异常："]
    for index, incident in enumerate(incidents[:5], start=1):
        lines.append(f"{index}. {incident.incident_id} {incident.title}，风险：{incident.severity}")
    return GateCommand(
        intent="list_incidents",
        reply_text="\n".join(lines),
        data={"items": [incident_to_dict(incident) for incident in incidents[:5]]},
    )


def _analyze_incident(
    text: str,
    runtime_mode: str,
    diagnosis_waker: Callable[[str], str | None] | None,
) -> GateCommand:
    incident_id = _extract_id(text, "inc_")
    if not incident_id:
        return GateCommand(intent="analyze_incident", reply_text="请指定事件 ID，例如：分析 inc_xxx。", data={})
    if runtime_mode not in {"diagnosis", "active"}:
        return GateCommand(
            intent="analyze_incident",
            reply_text="自动诊断仅在 diagnosis/active 模式启用，请稍后再试。",
            data={"incident_id": incident_id},
        )
    if diagnosis_waker is None:
        return GateCommand(
            intent="analyze_incident",
            reply_text="诊断服务未就绪，请稍后再试。",
            data={"incident_id": incident_id},
        )
    task_id = diagnosis_waker(incident_id)
    return GateCommand(
        intent="analyze_incident",
        reply_text=f"已受理事件 {incident_id} 的分析，后台诊断进行中。",
        data={"incident_id": incident_id, "diagnosis_task_id": task_id},
    )


def _request_approval(
    session: Session,
    text: str,
    actor_user: Any,
    runtime_mode: str,
    channel_id: str,
    incident_repository: IncidentRepository | None,
    approval_repository: ApprovalRepository | None,
) -> GateCommand:
    incident_id = _extract_id(text, "inc_")
    playbook_id = _extract_playbook_id(text)
    if not incident_id or not playbook_id:
        return GateCommand(
            intent="request_approval",
            reply_text="请使用：执行 nginx_config_test inc_xxx。",
            data={},
        )
    if not action_agents_take_over(runtime_mode):
        return GateCommand(
            intent="request_approval",
            reply_text="执行审批仅在 active 模式生效，当前无法创建。",
            data={"incident_id": incident_id, "playbook_id": playbook_id},
        )
    incident_repo = incident_repository or IncidentRepository(session)
    try:
        incident_repo.ensure_approval_is_actionable(incident_id, playbook_id)
    except ApprovalEligibilityError as exc:
        return GateCommand(
            intent="request_approval",
            reply_text=str(exc),
            data={"incident_id": incident_id, "playbook_id": playbook_id},
        )
    incident = incident_repo.get_or_create_manual(incident_id)
    params = {"asset_id": incident.asset_ids[0]} if incident.asset_ids else {}
    approval_repo = approval_repository or ApprovalRepository(session)
    approval_id = approval_repo.next_approval_id()
    approval = approval_repo.create(
        approval_id,
        incident_id,
        ApprovalRequestCreate(
            playbook_id=playbook_id,
            risk_level="R1",
            channel_id=channel_id,
            approval_group="交互 Agent 审批",
            params=params,
        ),
        requested_by_user_id=getattr(actor_user, "id", None),
    )
    return GateCommand(
        intent="request_approval",
        reply_text=(
            f"已创建审批 {approval.approval_request_id}：{playbook_id}。"
            f"该动作需要人工审批，请发送“批准 {approval.approval_request_id}”或"
            f"“拒绝 {approval.approval_request_id}”。"
        ),
        data=approval_to_dict(approval),
    )


def _decide_approval(
    session: Session,
    text: str,
    status: str,
    actor_user: Any,
    runtime_mode: str,
    channel_id: str,
    approval_repository: ApprovalRepository | None,
    playbook_executor_factory: PlaybookExecutorFactory | None,
) -> GateCommand:
    intent = "approve" if status == "approved" else "reject"
    approval_id = _extract_id(text, "apr_")
    if not approval_id:
        return GateCommand(intent=intent, reply_text="请指定审批 ID，例如：批准 apr_xxx。", data={})
    if not action_agents_take_over(runtime_mode):
        return GateCommand(
            intent=intent,
            reply_text="审批动作仅在 active 模式生效，当前无法处理。",
            data={"approval_request_id": approval_id},
        )
    approval_repo = approval_repository or ApprovalRepository(session)
    approval = approval_repo.get(approval_id)
    if approval is None:
        return GateCommand(intent=intent, reply_text=f"未找到审批 {approval_id}。", data={"approval_request_id": approval_id})
    allowed, reason = _can_decide(actor_user, approval)
    if not allowed:
        return GateCommand(intent=intent, reply_text=reason, data={"approval_request_id": approval_id})
    updated, applied = approval_repo.set_status_if_pending(approval_id, status)
    if updated is None:
        return GateCommand(intent=intent, reply_text=f"未找到审批 {approval_id}。", data={"approval_request_id": approval_id})
    if not applied:
        return GateCommand(
            intent=intent,
            reply_text=f"审批 {approval_id} 已处于 {updated.status}，不能重复处理。",
            data=approval_to_dict(updated),
        )
    verb = "已批准" if status == "approved" else "已拒绝"
    if status == "approved":
        action_run = approval_repo.create_action_run(approval_id)
        params = approval.params or {}
        executor_factory = playbook_executor_factory or (lambda _params: unavailable_playbook_executor)
        summary = execute_playbook(
            approval.playbook_id,
            params=_playbook_params(params),
            executor=executor_factory(params),
        )
        completed = approval_repo.complete_action_run(action_run.action_run_id, summary)
        action_status = completed.status if completed is not None else "unknown"
        return GateCommand(
            intent=intent,
            reply_text=(
                f"{verb} {approval_id}，已触发 {approval.playbook_id}，"
                f"执行结果：{_action_status_text(action_status)}。"
            ),
            data={"approval": approval_to_dict(updated), "action_run_status": action_status},
        )
    return GateCommand(intent=intent, reply_text=f"{verb} {approval_id}。", data=approval_to_dict(updated))


def _cancel_approval(
    text: str,
    actor_user: Any,
    runtime_mode: str,
    approval_repository: ApprovalRepository,
) -> GateCommand:
    approval_id = _extract_id(text, "apr_")
    if not approval_id:
        return GateCommand(intent="cancel", reply_text="请指定审批 ID，例如：取消 apr_xxx。", data={})
    if not action_agents_take_over(runtime_mode):
        return GateCommand(intent="cancel", reply_text="取消审批仅在 active 模式生效。", data={"approval_request_id": approval_id})
    approval = approval_repository.get(approval_id)
    if approval is None:
        return GateCommand(intent="cancel", reply_text=f"未找到审批 {approval_id}。", data={"approval_request_id": approval_id})
    if actor_user is None or getattr(actor_user, "id", None) != approval.requested_by_user_id:
        return GateCommand(intent="cancel", reply_text="仅发起人可以取消该审批。", data={"approval_request_id": approval_id})
    updated, applied = approval_repository.set_status_if_pending(approval_id, "cancelled")
    if updated is None:
        return GateCommand(intent="cancel", reply_text=f"未找到审批 {approval_id}。", data={"approval_request_id": approval_id})
    if not applied:
        return GateCommand(intent="cancel", reply_text=f"审批 {approval_id} 已处于 {updated.status}，无法取消。", data=approval_to_dict(updated))
    return GateCommand(intent="cancel", reply_text=f"已取消审批 {approval_id}。", data=approval_to_dict(updated))


def _can_decide(actor_user: Any, approval: Any) -> tuple[bool, str]:
    if actor_user is None:
        return False, "当前身份未绑定，无法审批。"
    if getattr(actor_user, "id", None) == approval.requested_by_user_id:
        return False, "申请人不能审批自己的请求，请由其他系统管理员处理。"
    role = getattr(actor_user, "role", "")
    if approval.risk_level == "R2" and role != "system_admin":
        return False, "R2 敏感操作仅系统管理员可批准。"
    if role not in {"system_admin", "operator"}:
        return False, "当前绑定身份无权审批，请由系统管理员处理。"
    return True, ""


__all__ = ["GATE_INTENTS", "GateCommand", "evaluate_im_command"]
