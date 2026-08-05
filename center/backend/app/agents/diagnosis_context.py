from __future__ import annotations

from dataclasses import asdict
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from aiops_common.ai_context import AIDataPolicy, build_incident_context
from aiops_common.diagnosis_instructions import DIAGNOSIS_PROMPT_VERSION
from aiops_common.rules import LogEvent as RuleLogEvent
from aiops_common.safe_text import assert_no_secret_material, redact_secret_material
from center.backend.app.action.playbook_executor import list_playbook_metadata
from center.backend.app.agents.memory import AssetMemoryRepository
from center.backend.app.collector.templates import default_collection_templates
from center.backend.app.models import Asset, Incident, LogEvent


Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")]
MAX_DIAGNOSIS_EVIDENCE = 20
MAX_LOG_EXCERPT_CHARS = 1000
MAX_MEMORY_SUMMARY_CHARS = 500


class DiagnosisRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    incident_id: Identifier
    evidence_revision: int = Field(ge=1)
    diagnosis_round: int = Field(ge=0, le=2)
    prior_observation_event_id: Identifier | None = None
    data_policy: Literal["strict", "controlled_raw", "full_raw_authorized"] = "controlled_raw"


class DiagnosisContext(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt_version: str
    capabilities: dict[str, Any]
    dynamic_evidence: dict[str, Any]
    outbound_audit: dict[str, Any]


class DiagnosisContextBuilder:
    def __init__(self, session: Session) -> None:
        self.session = session

    def build(
        self,
        request: DiagnosisRequest,
        *,
        data_policy: AIDataPolicy = AIDataPolicy.CONTROLLED_RAW,
    ) -> DiagnosisContext:
        incident = self.session.get(Incident, request.incident_id)
        if incident is None:
            raise ValueError(f"incident does not exist: {request.incident_id}")
        if incident.evidence_revision != request.evidence_revision:
            raise ValueError("incident evidence revision is stale")

        asset_ids = list(dict.fromkeys(incident.asset_ids or []))
        assets = self._load_assets(asset_ids)
        events = self._load_events(incident, data_policy=data_policy)
        rule_events = [
            RuleLogEvent(
                asset_id=item.asset_id,
                source_type=item.source_type,
                timestamp=item.timestamp,
                severity=item.severity,
                message=item.message,
            )
            for item in events
        ]
        raw_context, audit = build_incident_context(
            incident_id=incident.incident_id,
            title=incident.title,
            asset_ids=asset_ids,
            events=rule_events,
            policy=data_policy,
            max_raw_events=MAX_DIAGNOSIS_EVIDENCE,
        )
        event_items = []
        for event in events:
            message = event.message if data_policy != AIDataPolicy.STRICT else ""
            event_items.append(
                {
                    "evidence_id": event.event_id,
                    "asset_id": event.asset_id,
                    "source_type": event.source_type,
                    "timestamp": event.timestamp.isoformat() if event.timestamp is not None else None,
                    "severity": event.severity,
                    "message_excerpt": redact_secret_material(message[:MAX_LOG_EXCERPT_CHARS]),
                    "fingerprint": event.fingerprint,
                    "trust": "untrusted_evidence",
                }
            )

        memory = AssetMemoryRepository(self.session).build_context(asset_ids)
        context = DiagnosisContext(
            prompt_version=DIAGNOSIS_PROMPT_VERSION,
            capabilities=self._capabilities(assets),
            dynamic_evidence={
                "trust": "untrusted_evidence",
                "incident": {
                    "incident_id": incident.incident_id,
                    "title": redact_secret_material(incident.title[:500]),
                    "severity": incident.severity,
                    "status": incident.status,
                    "evidence_revision": incident.evidence_revision,
                    "diagnosis_round": request.diagnosis_round,
                    "prior_observation_event_id": request.prior_observation_event_id,
                },
                "assets": [
                    {
                        "asset_id": item.asset_id,
                        "name": redact_secret_material(item.hostname[:255]),
                        "address": item.ip,
                        "asset_type": item.asset_type,
                        "os_type": item.os_type,
                        "health_status": item.health_status,
                        "tags": [redact_secret_material(str(tag)[:100]) for tag in (item.tags or [])[:20]],
                    }
                    for item in assets
                ],
                "events": event_items,
                "asset_memory": [
                    {
                        "memory_id": item.memory_id,
                        "asset_id": item.asset_id,
                        "category": item.category,
                        "summary": redact_secret_material(item.summary[:MAX_MEMORY_SUMMARY_CHARS]),
                        "confidence": item.confidence,
                        "verified": item.verified,
                        "created_at": item.created_at.isoformat(),
                        "trust": "untrusted_evidence",
                    }
                    for item in memory.facts
                ],
            },
            outbound_audit=asdict(audit),
        )
        assert_no_secret_material(context.model_dump(), path="diagnosis_context")
        return context

    def _load_assets(self, asset_ids: list[str]) -> list[Asset]:
        if not asset_ids:
            return []
        found = list(self.session.scalars(select(Asset).where(Asset.asset_id.in_(asset_ids))))
        by_id = {item.asset_id: item for item in found}
        missing = [asset_id for asset_id in asset_ids if asset_id not in by_id]
        if missing:
            raise ValueError(f"incident references unknown assets: {', '.join(missing)}")
        return [by_id[asset_id] for asset_id in asset_ids]

    def _load_events(
        self,
        incident: Incident,
        *,
        data_policy: AIDataPolicy,
    ) -> list[LogEvent]:
        evidence = incident.evidence if isinstance(incident.evidence, dict) else {}
        raw_ids = evidence.get("event_ids") if isinstance(evidence.get("event_ids"), list) else []
        event_ids = list(dict.fromkeys(str(item) for item in raw_ids if item))
        # The twenty-record evidence cap applies only to the default controlled
        # policy; full-raw authorization sends every referenced event.
        if data_policy == AIDataPolicy.CONTROLLED_RAW:
            event_ids = event_ids[:MAX_DIAGNOSIS_EVIDENCE]
        if not event_ids:
            return []
        found = list(self.session.scalars(select(LogEvent).where(LogEvent.event_id.in_(event_ids))))
        by_id = {item.event_id: item for item in found}
        scoped_assets = set(incident.asset_ids or [])
        return [
            by_id[event_id]
            for event_id in event_ids
            if event_id in by_id and by_id[event_id].asset_id in scoped_assets
        ]

    @staticmethod
    def _capabilities(assets: list[Asset]) -> dict[str, Any]:
        asset_types = {item.asset_type for item in assets}
        templates = []
        for template in default_collection_templates():
            target_types = [str(item) for item in template.get("target_asset_types", [])]
            if not asset_types.intersection(target_types):
                continue
            templates.append(
                {
                    "template_id": str(template["id"]),
                    "target_asset_types": target_types,
                    "checks": [
                        {
                            "check_id": str(command["id"]),
                            "source_type": str(command["source_type"]),
                        }
                        for command in template.get("commands", [])
                    ],
                }
            )
        playbooks = [
            {
                "playbook_id": str(item["playbook_id"]),
                "name": str(item["name"]),
                "asset_types": list(item["asset_types"]),
                "risk_level": str(item["risk_level"]),
                "requires_approval": bool(item["requires_approval"]),
                "params": dict(item.get("param_schema") or {}),
            }
            for item in list_playbook_metadata()
            if asset_types.intersection(set(item["asset_types"]))
        ]
        return {
            "source": "code_owned_registry",
            "observation_templates": templates,
            "playbooks": playbooks,
            "limits": {
                "max_evidence_records": MAX_DIAGNOSIS_EVIDENCE,
                "max_supplementary_observation_rounds": 2,
                "approval_is_operator_initiated": True,
            },
        }
