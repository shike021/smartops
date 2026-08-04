from __future__ import annotations

from hashlib import sha256
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from aiops_common.agent_contracts import DiagnosisResult
from aiops_common.crypto import canonical_json
from aiops_common.safe_text import assert_no_secret_material
from center.backend.app.agents.diagnosis_context import DiagnosisContext, DiagnosisRequest
from center.backend.app.models import AIAnalysisRecord
from center.backend.app.services.audit import record_audit


class DiagnosisAnalysisRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def persist(
        self,
        request: DiagnosisRequest,
        result: DiagnosisResult,
        *,
        context: DiagnosisContext,
        task_id: str,
        request_id: str,
        is_final: bool,
    ) -> AIAnalysisRecord:
        existing = self.session.scalar(
            select(AIAnalysisRecord).where(AIAnalysisRecord.request_id == request_id)
        )
        if existing is not None:
            self._assert_replay_matches(existing, request, task_id)
            return existing

        response_payload = result.model_dump(mode="json")
        approval_required = bool(
            is_final and result.needs_action and result.recommended_playbooks
        )
        response_payload.update(
            {
                "incident_id": request.incident_id,
                "need_human_approval": approval_required,
                "approval_required": approval_required,
            }
        )
        request_audit = {
            **context.outbound_audit,
            "request_id": request_id,
            "context_hash": sha256(
                canonical_json(context.model_dump(mode="json")).encode("utf-8")
            ).hexdigest(),
            "workload": "incident_diagnosis",
            "prompt_version": context.prompt_version,
        }
        assert_no_secret_material(response_payload, path="diagnosis_analysis.response_payload")
        assert_no_secret_material(request_audit, path="diagnosis_analysis.request_audit")

        record = AIAnalysisRecord(
            analysis_id=f"analysis_{uuid4().hex[:20]}",
            incident_id=request.incident_id,
            data_policy=str(context.outbound_audit["data_policy"]),
            request_audit=request_audit,
            response_payload=response_payload,
            agent_task_id=task_id,
            evidence_revision=request.evidence_revision,
            diagnosis_round=request.diagnosis_round,
            request_id=request_id,
            is_final=is_final,
            prompt_version=context.prompt_version,
        )
        self.session.add(record)
        record_audit(
            self.session,
            "agent_diagnosis_analysis_created",
            {
                "analysis_id": record.analysis_id,
                "incident_id": request.incident_id,
                "task_id": task_id,
                "evidence_revision": request.evidence_revision,
                "diagnosis_round": request.diagnosis_round,
                "is_final": is_final,
            },
            source="agent_runtime",
            object_type="ai_analysis",
            object_id=record.analysis_id,
            result="success",
            risk_level="R0",
            summary="诊断 Agent 已生成结构化分析",
        )
        try:
            self.session.commit()
        except IntegrityError:
            self.session.rollback()
            existing = self.session.scalar(
                select(AIAnalysisRecord).where(AIAnalysisRecord.request_id == request_id)
            )
            if existing is None:
                raise
            self._assert_replay_matches(existing, request, task_id)
            return existing
        self.session.refresh(record)
        return record

    @staticmethod
    def _assert_replay_matches(
        record: AIAnalysisRecord,
        request: DiagnosisRequest,
        task_id: str,
    ) -> None:
        if (
            record.agent_task_id != task_id
            or record.incident_id != request.incident_id
            or record.evidence_revision != request.evidence_revision
            or record.diagnosis_round != request.diagnosis_round
        ):
            raise ValueError("diagnosis request id was reused with different provenance")
