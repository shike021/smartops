from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.orm import Session

from aiops_common.license import LicenseClaims
from center.backend.app.agents.model_factory import (
    ai_runtime_registration_enabled,
    build_diagnosis_model_client,
    build_execution_task_planner,
    build_interaction_model_client,
    codex_execution_enabled,
    configured_agent_model_transport,
)
from center.backend.app.agents.worker import get_agent_dispatcher
from center.backend.app.db.session import create_sqlite_memory_session_factory, initialize_database
from center.backend.app.services.licenses import LicenseStatusRepository

_INSTALLATION_ID = "inst_factory_test"


def _claims(
    *,
    enabled_features: list[str] | None = None,
    expires_at: datetime | None = None,
) -> LicenseClaims:
    now = datetime.now(timezone.utc)
    return LicenseClaims(
        license_id="lic_factory_test",
        customer_id="cust_1",
        partner_id="partner_1",
        installation_id=_INSTALLATION_ID,
        max_assets=10,
        enabled_features=enabled_features or ["ai_analysis", "collection"],
        allowed_modes=["diagnosis", "active"],
        issued_at=now - timedelta(days=1),
        expires_at=expires_at or (now + timedelta(days=30)),
        grace_period_days=7,
    )


def _seed_license(
    session: Session,
    claims: LicenseClaims,
    *,
    last_heartbeat_at: datetime | None = None,
    token: str | None = "test-installation-token",
) -> None:
    LicenseStatusRepository(session).upsert(
        claims,
        "active",
        last_heartbeat_at or datetime.now(timezone.utc),
        signed_license_token=token,
    )


@pytest.fixture
def db_session() -> Session:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with session_factory() as session:
        yield session


@pytest.fixture(autouse=True)
def _enable_diagnosis_mode(monkeypatch) -> None:
    monkeypatch.setenv("SMARTOPS_AGENT_RUNTIME_MODE", "diagnosis")
    monkeypatch.setenv("SMARTOPS_AGENT_RUNTIME_APPROVED_STAGE", "active")


class TestRegistrationEnabled:
    def test_disabled_without_license(self, db_session: Session) -> None:
        assert ai_runtime_registration_enabled(db_session) is False

    def test_disabled_with_expired_license(self, db_session: Session) -> None:
        _seed_license(
            db_session,
            _claims(expires_at=datetime.now(timezone.utc) - timedelta(days=1)),
        )
        assert ai_runtime_registration_enabled(db_session) is False

    def test_disabled_without_ai_analysis_feature(self, db_session: Session) -> None:
        _seed_license(db_session, _claims(enabled_features=["collection"]))
        assert ai_runtime_registration_enabled(db_session) is False

    def test_disabled_in_shadow_mode(self, db_session: Session, monkeypatch) -> None:
        _seed_license(db_session, _claims())
        monkeypatch.setenv("SMARTOPS_AGENT_RUNTIME_MODE", "shadow")
        monkeypatch.setenv("SMARTOPS_AGENT_RUNTIME_APPROVED_STAGE", "shadow")
        assert ai_runtime_registration_enabled(db_session) is False

    def test_enabled_with_valid_license_and_mode(self, db_session: Session) -> None:
        _seed_license(db_session, _claims())
        assert ai_runtime_registration_enabled(db_session) is True


class TestBuildDiagnosisModelClient:
    def test_returns_none_without_license(self, monkeypatch) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        assert build_diagnosis_model_client("ags_1", session_factory=session_factory) is None

    def test_returns_none_without_installation_token(self, monkeypatch) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            _seed_license(session, _claims(), token=None)
        assert build_diagnosis_model_client("ags_1", session_factory=session_factory) is None

    def test_constructs_client_with_center_codex_runtime_url_and_token(self, monkeypatch) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            _seed_license(session, _claims())
        monkeypatch.setenv("SMARTOPS_CODEX_RUNTIME_URL", "http://codex-runtime.example.test:8090")

        client = build_diagnosis_model_client("ags_1", session_factory=session_factory)

        assert client is not None
        assert client._cloud_url == "http://codex-runtime.example.test:8090"
        assert client._installation_token == "test-installation-token"
        assert client._session_id == "ags_1"

    def test_cloud_managed_test_transport_routes_analysis_to_cloud(self, monkeypatch) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            _seed_license(session, _claims())
        monkeypatch.setenv("SMARTOPS_AGENT_MODEL_TRANSPORT", "cloud_managed_test")
        monkeypatch.setenv("SMARTOPS_CLOUD_URL", "https://ops-cs.example.test")

        client = build_diagnosis_model_client("ags_cloud", session_factory=session_factory)
        with session_factory() as session:
            planner = build_execution_task_planner(session)

        assert client is not None
        assert client._cloud_url == "https://ops-cs.example.test"
        assert planner is not None
        assert planner.cloud_url == "https://ops-cs.example.test"
        assert configured_agent_model_transport() == "cloud_managed_test"
        assert codex_execution_enabled() is False

    def test_invalid_transport_fails_closed(self, monkeypatch) -> None:
        monkeypatch.setenv("SMARTOPS_AGENT_MODEL_TRANSPORT", "unexpected")

        with pytest.raises(ValueError, match="SMARTOPS_AGENT_MODEL_TRANSPORT"):
            configured_agent_model_transport()


class TestBuildInteractionModelClient:
    def test_constructs_client_with_valid_license(self, monkeypatch) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            _seed_license(session, _claims())

        client = build_interaction_model_client("ags_2", session_factory=session_factory)

        assert client is not None
        assert client._installation_token == "test-installation-token"
        assert client._session_id == "ags_2"


class TestDispatcherRegistration:
    def test_supervisor_registered_without_license(self, db_session: Session) -> None:
        dispatcher = get_agent_dispatcher(db_session)
        assert dispatcher.has_handler("supervisor") is True
        assert dispatcher.has_handler("diagnosis") is False
        assert dispatcher.has_handler("interaction") is False

    def test_diagnosis_registered_with_valid_license(self, db_session: Session) -> None:
        _seed_license(db_session, _claims())
        dispatcher = get_agent_dispatcher(db_session)
        assert dispatcher.has_handler("supervisor") is True
        assert dispatcher.has_handler("diagnosis") is True
        assert dispatcher.has_handler("interaction") is True

    def test_cloud_managed_test_uses_deterministic_phase_three(self, db_session: Session, monkeypatch) -> None:
        _seed_license(db_session, _claims())
        monkeypatch.setenv("SMARTOPS_AGENT_MODEL_TRANSPORT", "cloud_managed_test")

        dispatcher = get_agent_dispatcher(db_session)

        assert dispatcher._handlers["execution_verification"]._codex_executor is None

    def test_cloud_managed_planning_can_enable_codex_phase_three(self, db_session: Session, monkeypatch) -> None:
        _seed_license(db_session, _claims())
        monkeypatch.setenv("SMARTOPS_AGENT_MODEL_TRANSPORT", "cloud_managed_test")
        monkeypatch.setenv("SMARTOPS_CODEX_EXECUTION_ENABLED", "true")

        dispatcher = get_agent_dispatcher(db_session)

        assert dispatcher._handlers["execution_verification"]._codex_executor is not None

    def test_diagnosis_not_registered_without_ai_analysis(self, db_session: Session) -> None:
        _seed_license(db_session, _claims(enabled_features=["collection"]))
        dispatcher = get_agent_dispatcher(db_session)
        assert dispatcher.has_handler("supervisor") is True
        assert dispatcher.has_handler("diagnosis") is False
        assert dispatcher.has_handler("interaction") is False

    def test_detection_gate_uses_registered_handlers(self, db_session: Session) -> None:
        dispatcher = get_agent_dispatcher(db_session)
        detection = dispatcher._handlers["detection"]
        assert detection.supervisor_enabled() is False

    def test_detection_gate_enabled_with_licensed_runtime(self, db_session: Session) -> None:
        _seed_license(db_session, _claims())
        dispatcher = get_agent_dispatcher(db_session)
        detection = dispatcher._handlers["detection"]
        assert detection.supervisor_enabled() is True
