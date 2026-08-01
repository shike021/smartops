from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from aiops_common.rules import RuleEngine, default_rules
from center.backend.app.agents.repository import (
    AgentRuntimeRepository,
    ClaimedAgentTask,
)
from center.backend.app.agents.runtime import AgentDispatchResult
from center.backend.app.agents.tool_registry import ToolRegistry
from center.backend.app.agents.tools import (
    ToolDefinition,
    ToolExecutionContext,
    ToolResult,
)
from center.backend.app.models import (
    AgentSession,
    AgentTask,
    CollectionRun,
    Incident,
    LogEvent,
)
from center.backend.app.services.audit import record_audit


Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")]


class DetectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    collection_run_id: Identifier
    purpose: Literal["scheduled", "manual", "diagnosis_followup", "agent"] = "scheduled"
    agent_task_id: Identifier | None = None
    agent_session_id: str | None = None


class DetectionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    outcome: Literal["created", "updated", "duplicate", "ignored"]
    incident_id: str | None = None
    evidence_revision: int | None = None
    severity: str | None = None
    diagnosis_task_id: str | None = None


_SEVERITY_RANK = {"info": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}


class DetectionAgent:
    def __init__(
        self,
        session: Any,
        *,
        diagnosis_enabled: Callable[[], bool] | None = None,
    ) -> None:
        self.session = session
        self.diagnosis_enabled = diagnosis_enabled or (lambda: False)
        self.tool_registry = ToolRegistry(session)
        self.tool_registry.register(
            ToolDefinition(
                name="detection.run",
                version="v1",
                description="对采集结果执行事件检测并管理证据版本",
                risk_level="R0",
                side_effect=False,
                allowed_agents=frozenset({"detection"}),
                required_roles=frozenset(),
                timeout_seconds=30,
                idempotent=True,
                audit_category="agent.detection.run",
            ),
            input_schema=DetectionRequest,
            handler=self._run_detection,
            safe_summary=lambda output: ToolResult(
                status="success",
                output_summary={
                    "outcome": output["outcome"],
                    "incident_id": output.get("incident_id"),
                    "evidence_revision": output.get("evidence_revision"),
                    "severity": output.get("severity"),
                    "diagnosis_task_id": output.get("diagnosis_task_id"),
                },
                object_refs=_safe_tool_object_refs(output),
            ),
        )

    def run(self, task: ClaimedAgentTask) -> AgentDispatchResult:
        if task.agent_type != "detection":
            raise ValueError("detection agent received a task for another agent")
        runtime_session = self.session.get(AgentSession, task.session_id)
        if runtime_session is None:
            raise ValueError("detection agent session does not exist")
        result = self.tool_registry.invoke(
            "detection.run.v1",
            ToolExecutionContext(
                session_id=task.session_id,
                task_id=task.task_id,
                step_id=task.step_id,
                agent_type="detection",
                actor_user_id=None,
                actor_role=None,
                idempotency_key=task.task_id,
                expected_risk_level="R0",
            ),
            {
                "collection_run_id": task.input_refs.get("collection_run_id", ""),
                "purpose": task.input_refs.get("purpose", "scheduled"),
                "agent_task_id": task.task_id,
                "agent_session_id": task.session_id,
            },
        )
        output_summary = dict(result.output_summary)
        _record_detection_audit(self.session, output_summary, task)
        return AgentDispatchResult.completed(output_summary)

    def _run_detection(
        self,
        _context: ToolExecutionContext,
        request: DetectionRequest,
        _timeout_seconds: int,
    ) -> dict[str, Any]:
        run = self.session.get(CollectionRun, request.collection_run_id)
        if run is None:
            return {
                "outcome": "ignored",
                "incident_id": None,
                "evidence_revision": None,
                "severity": None,
                "diagnosis_task_id": None,
            }
        log_events = list(
            self.session.scalars(
                select(LogEvent).where(
                    LogEvent.collection_run_id == request.collection_run_id
                )
            )
        )
        if not log_events:
            return {
                "outcome": "ignored",
                "incident_id": None,
                "evidence_revision": None,
                "severity": None,
                "diagnosis_task_id": None,
            }
        rules_log_events = [
            _to_rule_log_event(event) for event in log_events
        ]
        engine = RuleEngine(default_rules())
        detected = engine.evaluate(rules_log_events)
        if not detected:
            return {
                "outcome": "ignored",
                "incident_id": None,
                "evidence_revision": None,
                "severity": None,
                "diagnosis_task_id": None,
            }
        results: list[dict[str, Any]] = []
        for rule_incident in detected:
            result = _upsert_incident_with_revision(
                self.session,
                rule_incident,
                request.collection_run_id,
                agent_session_id=request.agent_session_id,
                diagnosis_enabled=self.diagnosis_enabled,
            )
            results.append(result)
        if not results:
            return {
                "outcome": "ignored",
                "incident_id": None,
                "evidence_revision": None,
                "severity": None,
                "diagnosis_task_id": None,
            }
        primary = results[0]
        return {
            "outcome": primary["outcome"],
            "incident_id": primary["incident_id"],
            "evidence_revision": primary["evidence_revision"],
            "severity": primary["severity"],
            "diagnosis_task_id": primary.get("diagnosis_task_id"),
            "all_results": results,
        }


def _record_detection_audit(
    session: Any,
    output: dict[str, Any],
    task: ClaimedAgentTask,
) -> None:
    incident_id = output.get("incident_id")
    if not incident_id:
        return
    outcome = output.get("outcome")
    if outcome in {"duplicate", "ignored"}:
        return
    record_audit(
        session,
        "agent_detection_completed",
        {
            "task_id": task.task_id,
            "session_id": task.session_id,
            "incident_id": incident_id,
            "outcome": outcome,
            "evidence_revision": output.get("evidence_revision"),
        },
        source="agent",
        result="success",
    )


def _upsert_incident_with_revision(
    session: Any,
    rule_incident: Any,
    collection_run_id: str,
    *,
    agent_session_id: str | None = None,
    diagnosis_enabled: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    event_ids_from_rules = [
        getattr(event, "event_id", "")
        for event in rule_incident.related_events
        if getattr(event, "event_id", "")
    ]
    orm_events = list(
        session.scalars(
            select(LogEvent).where(LogEvent.event_id.in_(event_ids_from_rules))
        )
    ) if event_ids_from_rules else []
    event_fingerprints = sorted({
        str(getattr(event, "fingerprint", ""))
        for event in orm_events
        if getattr(event, "fingerprint", "")
    })
    evidence = {
        "collection_run_id": collection_run_id,
        "rule_id": rule_incident.rule_id,
        "event_ids": event_ids_from_rules,
        "source_types": sorted({event.source_type for event in rule_incident.related_events}),
        "fingerprints": event_fingerprints,
    }
    existing = session.get(Incident, rule_incident.incident_id)
    if existing is None:
        record = Incident(
            incident_id=rule_incident.incident_id,
            title=rule_incident.title,
            severity=rule_incident.severity,
            status="open",
            asset_ids=rule_incident.asset_ids,
            evidence=evidence,
            evidence_revision=1,
        )
        session.add(record)
        session.flush()
        diagnosis_task_id = _create_diagnosis_task(
            session,
            record,
            agent_session_id=agent_session_id,
            diagnosis_enabled=diagnosis_enabled,
        )
        return {
            "outcome": "created",
            "incident_id": record.incident_id,
            "evidence_revision": record.evidence_revision,
            "severity": record.severity,
            "diagnosis_task_id": diagnosis_task_id,
        }
    previous_fingerprints = set()
    existing_evidence = existing.evidence if isinstance(existing.evidence, dict) else {}
    if isinstance(existing_evidence.get("fingerprints"), list):
        previous_fingerprints = set(existing_evidence["fingerprints"])
    new_fingerprints = set(event_fingerprints)
    evidence_changed = new_fingerprints != previous_fingerprints
    severity_upgraded = _SEVERITY_RANK.get(rule_incident.severity, -1) > _SEVERITY_RANK.get(existing.severity, -1)
    if not evidence_changed and not severity_upgraded:
        existing.title = rule_incident.title
        existing.asset_ids = rule_incident.asset_ids
        existing.evidence = evidence
        session.flush()
        return {
            "outcome": "duplicate",
            "incident_id": existing.incident_id,
            "evidence_revision": existing.evidence_revision,
            "severity": existing.severity,
            "diagnosis_task_id": None,
        }
    existing.title = rule_incident.title
    if severity_upgraded:
        existing.severity = rule_incident.severity
    existing.asset_ids = rule_incident.asset_ids
    existing.evidence = evidence
    existing.evidence_revision = (existing.evidence_revision or 1) + 1
    session.flush()
    diagnosis_task_id = _create_diagnosis_task(
        session,
        existing,
        agent_session_id=agent_session_id,
        diagnosis_enabled=diagnosis_enabled,
    )
    return {
        "outcome": "updated",
        "incident_id": existing.incident_id,
        "evidence_revision": existing.evidence_revision,
        "severity": existing.severity,
        "diagnosis_task_id": diagnosis_task_id,
    }


def _create_diagnosis_task(
    session: Any,
    incident: Any,
    *,
    agent_session_id: str | None = None,
    diagnosis_enabled: Callable[[], bool] | None = None,
) -> str | None:
    if diagnosis_enabled is None or not diagnosis_enabled():
        return None
    idempotency_key = (
        f"incident:{incident.incident_id}:revision:{incident.evidence_revision}:diagnosis"
    )
    repository = AgentRuntimeRepository(session)
    existing_task = session.scalar(
        select(AgentTask).where(AgentTask.idempotency_key == idempotency_key)
    )
    if existing_task is not None:
        return existing_task.task_id
    if agent_session_id is not None:
        agent_session = session.get(AgentSession, agent_session_id)
        if agent_session is not None and agent_session.runtime_mode not in {
            "diagnosis",
            "active",
        }:
            return None
    task = repository.enqueue_task(
        session_id=agent_session_id or _ensure_detection_session(session, incident),
        agent_type="diagnosis",
        objective=f"诊断事件 {incident.incident_id}",
        idempotency_key=idempotency_key,
        input_refs={
            "incident_id": incident.incident_id,
            "evidence_revision": incident.evidence_revision,
        },
    )
    return task.task_id


def _ensure_detection_session(
    session: Any,
    incident: Any,
) -> str:
    repository = AgentRuntimeRepository(session)
    runtime_session = repository.create_session(
        kind="incident_detected",
        goal=f"检测到事件 {incident.incident_id}",
        trigger_source="scheduled",
        incident_id=incident.incident_id,
        asset_ids=incident.asset_ids or [],
        evidence_revision=incident.evidence_revision,
        runtime_mode=_configured_runtime_mode(),
    )
    repository.update_session_status(
        runtime_session.session_id,
        "running",
        expected_version=runtime_session.version,
    )
    return runtime_session.session_id


def _configured_runtime_mode() -> str:
    from center.backend.app.agents.modes import configured_agent_runtime_mode
    return configured_agent_runtime_mode()


def _to_rule_log_event(log_event: Any) -> Any:
    from aiops_common.rules import LogEvent as RuleLogEvent
    return RuleLogEvent(
        asset_id=log_event.asset_id,
        source_type=log_event.source_type,
        timestamp=log_event.timestamp,
        severity=log_event.severity,
        message=log_event.message,
        event_id=log_event.event_id,
    )


def _safe_tool_object_refs(output: dict[str, Any]) -> dict[str, str]:
    refs: dict[str, str] = {}
    if output.get("incident_id"):
        refs["incident_id"] = output["incident_id"]
    if output.get("diagnosis_task_id"):
        refs["diagnosis_task_id"] = output["diagnosis_task_id"]
    return refs


def enqueue_detection_for_collection_run(
    session: Any,
    collection_run_id: str,
) -> str | None:
    """Create and enqueue a detection agent task for a completed collection run.

    Called after observation event publication in the collection worker.
    Only creates a task when the associated agent session is in diagnosis/active mode.
    """
    run = session.get(CollectionRun, collection_run_id)
    if run is None or run.agent_task_id is None:
        return None
    observation_task = session.get(AgentTask, run.agent_task_id)
    if observation_task is None:
        return None
    agent_session = session.get(AgentSession, observation_task.session_id)
    if agent_session is None or agent_session.runtime_mode not in {
        "diagnosis",
        "active",
    }:
        return None
    idempotency_key = f"detection:collection_run:{collection_run_id}"
    repository = AgentRuntimeRepository(session)
    existing = session.scalar(
        select(AgentTask).where(AgentTask.idempotency_key == idempotency_key)
    )
    if existing is not None:
        return existing.task_id
    try:
        task = repository.enqueue_task(
            session_id=agent_session.session_id,
            agent_type="detection",
            objective=f"检测采集结果 {collection_run_id}",
            idempotency_key=idempotency_key,
            input_refs={
                "collection_run_id": collection_run_id,
                "purpose": run.trigger_source or "scheduled",
            },
        )
        return task.task_id
    except Exception:
        return None
