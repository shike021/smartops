from __future__ import annotations

import os
from collections.abc import Callable
from datetime import timezone
from typing import Any

from aiops_common.license import LicenseClaims, LicensePolicy
from center.backend.app.agents.modes import configured_agent_runtime_mode
from center.backend.app.agents.model_client import ManagedAgentModelClient
from center.backend.app.db.session import SessionLocal
from center.backend.app.services.licenses import LicenseStatusRepository


_AGENT_MODEL_TRANSPORTS = {"center_codex", "cloud_managed_test"}


def configured_agent_model_transport() -> str:
    """Return the explicit model transport without silently changing trust boundaries."""
    value = os.getenv("SMARTOPS_AGENT_MODEL_TRANSPORT", "center_codex").strip().lower()
    if value not in _AGENT_MODEL_TRANSPORTS:
        raise ValueError(
            "SMARTOPS_AGENT_MODEL_TRANSPORT must be center_codex or cloud_managed_test"
        )
    return value


def _managed_model_url() -> str:
    if configured_agent_model_transport() == "cloud_managed_test":
        return os.getenv("SMARTOPS_CLOUD_URL", "http://localhost:8001")
    return os.getenv("SMARTOPS_CODEX_RUNTIME_URL", "http://center-codex-runtime:8090")


def codex_execution_enabled() -> bool:
    """Return the explicit post-approval Codex MCP execution switch.

    Planning/risk transport and execution orchestration are separate concerns:
    test-stage planning may still use Cloud managed AI while the approved task
    is executed by the Center Codex Runtime through a scoped MCP capability.
    """
    value = os.getenv("SMARTOPS_CODEX_EXECUTION_ENABLED", "false").strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    raise ValueError("SMARTOPS_CODEX_EXECUTION_ENABLED must be true or false")


def _licensed_claims(session: Any) -> tuple[LicenseClaims, Any] | None:
    """Return the persisted license claims when they allow managed AI.

    Reads the database directly (never process-global state) and fails closed
    when the license is missing, malformed, expired, or heartbeat-late.
    """
    record = LicenseStatusRepository(session).latest()
    if record is None:
        return None
    try:
        claims = LicenseClaims.from_payload(record.token_payload)
    except (KeyError, TypeError, ValueError):
        return None
    last_heartbeat_at = record.last_heartbeat_at
    if last_heartbeat_at is not None and last_heartbeat_at.tzinfo is None:
        last_heartbeat_at = last_heartbeat_at.replace(tzinfo=timezone.utc)
    if not LicensePolicy().evaluate(claims, last_heartbeat_at).can("ai_analysis"):
        return None
    return claims, record


def ai_runtime_registration_enabled(session: Any) -> bool:
    """Whether model-backed Agents may register with the dispatcher.

    Requires an effective ``diagnosis``/``active`` runtime mode and a persisted
    license that grants ``ai_analysis``. Registration never leaks the token.
    """
    if configured_agent_runtime_mode() not in {"diagnosis", "active"}:
        return False
    return _licensed_claims(session) is not None


def _build_model_client(
    session_id: str,
    *,
    session_factory: Callable[[], Any] = SessionLocal,
) -> ManagedAgentModelClient | None:
    with session_factory() as session:
        licensed = _licensed_claims(session)
        if licensed is None:
            return None
        claims, _record = licensed
        installation_token = LicenseStatusRepository(session).get_signed_license_token(
            claims.installation_id
        )
        if not installation_token:
            return None
        return ManagedAgentModelClient(
            cloud_url=_managed_model_url(),
            installation_token=installation_token,
            session_id=session_id,
            session_factory=session_factory,
        )


def build_diagnosis_model_client(
    session_id: str,
    *,
    session_factory: Callable[[], Any] = SessionLocal,
) -> ManagedAgentModelClient | None:
    return _build_model_client(session_id, session_factory=session_factory)


def build_interaction_model_client(
    session_id: str,
    *,
    session_factory: Callable[[], Any] = SessionLocal,
) -> ManagedAgentModelClient | None:
    return _build_model_client(session_id, session_factory=session_factory)


def build_execution_risk_model_client(
    session_id: str,
    *,
    session_factory: Callable[[], Any] = SessionLocal,
) -> ManagedAgentModelClient | None:
    return _build_model_client(session_id, session_factory=session_factory)


def build_execution_task_planner(session: Any) -> Any | None:
    """Build the phase-1 planner from persisted license state for a Worker process."""
    licensed = _licensed_claims(session)
    if licensed is None:
        return None
    claims, _record = licensed
    installation_token = LicenseStatusRepository(session).get_signed_license_token(
        claims.installation_id
    )
    if not installation_token:
        return None
    from center.backend.app.services.execution_tasks import ManagedExecutionTaskPlanner

    return ManagedExecutionTaskPlanner(
        cloud_url=_managed_model_url(),
        installation_token=installation_token,
    )


__all__ = [
    "ai_runtime_registration_enabled",
    "build_diagnosis_model_client",
    "build_execution_task_planner",
    "build_execution_risk_model_client",
    "build_interaction_model_client",
    "codex_execution_enabled",
    "configured_agent_model_transport",
]
