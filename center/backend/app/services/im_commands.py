from __future__ import annotations

import re
from typing import Any, Callable

from sqlalchemy.orm import Session

from center.backend.app.action.playbook_executor import PlaybookCommandExecutor, execute_playbook, unavailable_playbook_executor
from center.backend.app.analyzer.provider import AIAnalysisProvider, AIProviderError
from center.backend.app.auth.service import AuthenticatedCenterUser
from center.backend.app.schemas import ApprovalRequestCreate, IMCommandRequest
from center.backend.app.services.incidents import ApprovalEligibilityError, ApprovalRepository, IncidentRepository, action_run_to_dict, approval_to_dict, incident_to_dict, record_audit


PlaybookExecutorFactory = Callable[[dict[str, Any]], PlaybookCommandExecutor]


def handle_im_command(
    session: Session,
    command: IMCommandRequest,
    ai_provider: AIAnalysisProvider | None = None,
    playbook_executor_factory: PlaybookExecutorFactory | None = None,
    actor: AuthenticatedCenterUser | None = None,
) -> dict[str, Any]:
    text = _normalize_text(command.text)
    intent = _detect_intent(text)
    record_audit(
        session,
        "im_command_received",
        {
            "channel_type": command.channel_type,
            "channel_id": command.channel_id,
            "conversation_id": command.conversation_id,
            "sender_id": command.sender_id,
            "intent": intent,
        },
        source="im",
    )

    if intent == "list_incidents":
        result = _reply_list_incidents(session)
    elif intent == "analyze_incident":
        result = _reply_analyze_incident(session, text, ai_provider)
    elif intent == "request_playbook_approval":
        result = _reply_request_playbook_approval(session, text, command, actor)
    elif intent == "approve_request":
        result = _reply_decide_approval(session, text, "approved", playbook_executor_factory, actor)
    elif intent == "reject_request":
        result = _reply_decide_approval(session, text, "rejected", playbook_executor_factory, actor)
    else:
        result = _reply_operator_chat(text, ai_provider)

    record_audit(
        session,
        "im_command_replied",
        {
            "channel_type": command.channel_type,
            "channel_id": command.channel_id,
            "conversation_id": command.conversation_id,
            "sender_id": command.sender_id,
            "intent": result["intent"],
        },
        source="im",
    )
    session.commit()
    return result


def _reply_list_incidents(session: Session) -> dict[str, Any]:
    incidents = [incident for incident in IncidentRepository(session).list() if incident.status == "open"]
    if not incidents:
        return {"intent": "list_incidents", "reply_text": "当前没有未处理异常。", "data": {"items": []}}
    lines = ["发现未处理异常："]
    for index, incident in enumerate(incidents[:5], start=1):
        lines.append(f"{index}. {incident.incident_id} {incident.title}，风险：{incident.severity}")
    return {
        "intent": "list_incidents",
        "reply_text": "\n".join(lines),
        "data": {"items": [incident_to_dict(incident) for incident in incidents[:5]]},
    }


def _reply_analyze_incident(session: Session, text: str, ai_provider: AIAnalysisProvider | None) -> dict[str, Any]:
    incident_id = _extract_id(text, "inc_")
    if not incident_id:
        return {"intent": "analyze_incident", "reply_text": "请指定事件 ID，例如：分析 inc_xxx。", "data": {}}
    if ai_provider is None:
        return {"intent": "analyze_incident", "reply_text": "托管 AI 服务未启用，暂时无法分析。", "data": {"incident_id": incident_id}}
    analysis = IncidentRepository(session).create_analysis(incident_id, "controlled_raw", ai_provider)
    playbooks = analysis.get("recommended_playbooks") or []
    playbook_text = "、".join(str(item.get("playbook_id")) for item in playbooks if isinstance(item, dict) and item.get("playbook_id")) or "暂无"
    approval_hint = (
        "已给出可执行处理建议，可发送“执行 <推荐 Playbook> <事件 ID>”发起审批。"
        if analysis.get("approval_required")
        else "AI 未给出需要审批的可执行处理建议，无需发起审批。"
    )
    reply = "\n".join(
        [
            f"事件 {incident_id} 分析完成：",
            str(analysis.get("summary") or "暂无摘要"),
            f"风险等级：{analysis.get('severity', 'unknown')}，置信度：{analysis.get('confidence', '-')}",
            f"推荐 Playbook：{playbook_text}",
            approval_hint,
        ]
    )
    return {"intent": "analyze_incident", "reply_text": reply, "data": analysis}


def _reply_operator_chat(text: str, ai_provider: AIAnalysisProvider | None) -> dict[str, Any]:
    if ai_provider is None:
        return {
            "intent": "operator_chat_unavailable",
            "reply_text": "智能问答暂未就绪。可发送“查看异常”、“分析 inc_xxx”或“执行 nginx_config_test inc_xxx”。",
            "data": {},
        }
    try:
        response = ai_provider.analyze({"task": "operator_chat", "user_message": text[:1000]})
    except AIProviderError:
        return {
            "intent": "operator_chat_unavailable",
            "reply_text": "智能问答暂时不可用。可发送“查看异常”、“分析 inc_xxx”或“执行 nginx_config_test inc_xxx”。",
            "data": {},
        }
    reply = str(response.get("summary") or "").strip()
    if not reply:
        return {
            "intent": "operator_chat_unavailable",
            "reply_text": "智能问答未返回有效内容。可发送“查看异常”、“分析 inc_xxx”或“执行 nginx_config_test inc_xxx”。",
            "data": {},
        }
    return {"intent": "operator_chat", "reply_text": reply[:1200], "data": {}}


def _reply_request_playbook_approval(
    session: Session,
    text: str,
    command: IMCommandRequest,
    actor: AuthenticatedCenterUser | None,
) -> dict[str, Any]:
    incident_id = _extract_id(text, "inc_")
    playbook_id = _extract_playbook_id(text)
    if not incident_id or not playbook_id:
        return {"intent": "request_playbook_approval", "reply_text": "请使用：执行 nginx_config_test inc_xxx。", "data": {}}
    incident_repository = IncidentRepository(session)
    try:
        incident_repository.ensure_approval_is_actionable(incident_id, playbook_id)
    except ApprovalEligibilityError as exc:
        return {
            "intent": "request_playbook_approval",
            "reply_text": str(exc),
            "data": {"incident_id": incident_id, "playbook_id": playbook_id},
        }
    incident = incident_repository.get_or_create_manual(incident_id)
    params = {"asset_id": incident.asset_ids[0]} if incident.asset_ids else {}
    repository = ApprovalRepository(session)
    approval_id = repository.next_approval_id()
    approval = repository.create(
        approval_id,
        incident_id,
        ApprovalRequestCreate(
            playbook_id=playbook_id,
            risk_level="R1",
            channel_id=command.channel_id,
            approval_group="IM 交互审批",
            params=params,
        ),
        requested_by_user_id=actor.id if actor else None,
    )
    return {
        "intent": "request_playbook_approval",
        "reply_text": f"已创建审批 {approval.approval_request_id}：{playbook_id}。该动作需要人工审批，请发送“批准 {approval.approval_request_id}”或“拒绝 {approval.approval_request_id}”。",
        "data": approval_to_dict(approval),
    }


def _reply_decide_approval(
    session: Session,
    text: str,
    status: str,
    playbook_executor_factory: PlaybookExecutorFactory | None,
    actor: AuthenticatedCenterUser | None,
) -> dict[str, Any]:
    approval_id = _extract_id(text, "apr_")
    intent = "approve_request" if status == "approved" else "reject_request"
    if not approval_id:
        return {"intent": intent, "reply_text": "请指定审批 ID，例如：批准 apr_xxx。", "data": {}}
    repository = ApprovalRepository(session)
    if actor is not None and actor.role != "system_admin":
        return {"intent": intent, "reply_text": "当前绑定身份无权审批，请由系统管理员处理。", "data": {"approval_request_id": approval_id}}
    existing = repository.get(approval_id)
    if actor is not None and existing is not None and existing.requested_by_user_id == actor.id:
        return {"intent": intent, "reply_text": "申请人不能审批自己的请求，请由其他系统管理员处理。", "data": {"approval_request_id": approval_id}}
    approval = repository.set_status(approval_id, status)
    if approval is None:
        return {"intent": intent, "reply_text": f"未找到审批 {approval_id}。", "data": {"approval_request_id": approval_id}}
    verb = "已批准" if status == "approved" else "已拒绝"
    if status == "approved":
        params = approval.params or {}
        action_run = repository.create_action_run(approval_id)
        executor_factory = playbook_executor_factory or (lambda _params: unavailable_playbook_executor)
        summary = execute_playbook(approval.playbook_id, params=_playbook_params(params), executor=executor_factory(params))
        completed = repository.complete_action_run(action_run.action_run_id, summary)
        action_status = completed.status if completed is not None else "unknown"
        return {
            "intent": intent,
            "reply_text": f"{verb} {approval_id}，已触发 {approval.playbook_id}，执行结果：{_action_status_text(action_status)}。验证结果已写入审计闭环。",
            "data": {"approval": approval_to_dict(approval), "action_run": action_run_to_dict(completed or action_run)},
        }
    return {
        "intent": intent,
        "reply_text": f"{verb} {approval_id}。执行类动作会继续遵守 R1 Playbook 安全门控和审计要求。",
        "data": approval_to_dict(approval),
    }


def _normalize_text(text: str) -> str:
    return re.sub(r"@SmartOps\s*", "", text, flags=re.IGNORECASE).strip()


def _detect_intent(text: str) -> str:
    if "查看异常" in text or "异常" == text:
        return "list_incidents"
    if text.startswith("分析") or text.startswith("给出修改建议") or text.startswith("修改建议"):
        return "analyze_incident"
    if text.startswith("执行"):
        return "request_playbook_approval"
    if text.startswith("批准"):
        return "approve_request"
    if text.startswith("拒绝"):
        return "reject_request"
    return "help"


def _extract_id(text: str, prefix: str) -> str | None:
    match = re.search(rf"\b({re.escape(prefix)}[\w-]+)\b", text)
    return match.group(1) if match else None


def _extract_playbook_id(text: str) -> str | None:
    match = re.search(r"\b((?:nginx|caddy)_[a-z_]+)\b", text)
    return match.group(1) if match else None


def _playbook_params(params: dict[str, Any]) -> dict[str, str]:
    return {key: str(value) for key, value in params.items() if value is not None}


def _action_status_text(status: str) -> str:
    return {"success": "成功", "failed": "失败", "queued": "排队中"}.get(status, status)
