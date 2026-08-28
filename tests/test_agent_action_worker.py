from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from aiops_common.license import LicenseClaims
from center.backend.app.action.playbook_executor import CommandResult
from center.backend.app.db.session import (
    create_sqlite_memory_session_factory,
    initialize_database,
)
from center.backend.app.models import (
    ActionRun,
    ApprovalRequest,
    AssetActionLease,
    LicenseStatus,
)
from center.backend.app.worker.actions import (
    _acquire_asset_leases,
    run_action_task_worker,
)


def _license_payload(*, expires_at: datetime) -> dict:
    return LicenseClaims(
        license_id="lic_worker",
        customer_id="customer_worker",
        partner_id="partner_worker",
        installation_id="install_worker",
        max_assets=10,
        enabled_features=["playbook_execution"],
        allowed_modes=["playbook"],
        issued_at=datetime.now(timezone.utc) - timedelta(days=1),
        expires_at=expires_at,
        grace_period_days=7,
    ).to_payload()


def _seed_action(
    session,
    *,
    license_status: str = "active",
    expires_at: datetime | None = None,
) -> None:
    now = datetime.now(timezone.utc)
    session.add(
        LicenseStatus(
            installation_id="install_worker",
            license_id="lic_worker",
            status=license_status,
            last_heartbeat_at=now,
            token_payload=_license_payload(expires_at=expires_at or now + timedelta(days=1)),
        )
    )
    session.add(
        ApprovalRequest(
            approval_request_id="apr_worker",
            incident_id="inc_worker",
            playbook_id="nginx_reload",
            risk_level="R1",
            status="approved",
            channel_id="",
            approval_group="admins",
            params={"asset_id": "asset_worker", "service_name": "nginx"},
        )
    )
    session.add(
        ActionRun(
            action_run_id="act_worker",
            approval_request_id="apr_worker",
            status="queued",
        )
    )
    session.commit()


def test_successful_action_releases_the_acquired_lease(monkeypatch) -> None:
    import center.backend.app.worker.actions as actions

    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with session_factory() as session:
        _seed_action(session)

    monkeypatch.setattr(
        actions,
        "_build_playbook_executor",
        lambda session, asset_ids, ssh_runner: (
            lambda command, timeout: CommandResult(command, "ok", "", 0)
        ),
    )

    result = run_action_task_worker("act_worker", session_factory=session_factory)

    assert result["status"] == "success"
    with session_factory() as session:
        assert session.get(AssetActionLease, "asset_worker").state == "released"


@pytest.mark.parametrize(
    ("license_status", "expires_at"),
    [
        ("disabled", None),
        ("active", datetime.now(timezone.utc) - timedelta(minutes=1)),
    ],
)
def test_action_worker_rejects_disabled_or_expired_license(
    monkeypatch,
    license_status: str,
    expires_at: datetime | None,
) -> None:
    import center.backend.app.worker.actions as actions

    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with session_factory() as session:
        _seed_action(session, license_status=license_status, expires_at=expires_at)

    monkeypatch.setattr(
        actions,
        "_build_playbook_executor",
        lambda session, asset_ids, ssh_runner: (
            lambda command, timeout: CommandResult(command, "ok", "", 0)
        ),
    )

    with pytest.raises(ValueError, match="license does not permit"):
        run_action_task_worker("act_worker", session_factory=session_factory)

    with session_factory() as session:
        assert session.get(ActionRun, "act_worker").status == "failed"
        assert session.get(AssetActionLease, "asset_worker") is None


def test_execute_phase_transport_failure_is_isolated_as_uncertain(monkeypatch) -> None:
    import center.backend.app.worker.actions as actions

    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with session_factory() as session:
        _seed_action(session)

    calls = 0

    def executor(command: str, timeout: int) -> CommandResult:
        nonlocal calls
        calls += 1
        if calls == 3:
            raise ConnectionError("SSH connection lost after command send")
        return CommandResult(command, "ok", "", 0)

    monkeypatch.setattr(
        actions,
        "_build_playbook_executor",
        lambda session, asset_ids, ssh_runner: executor,
    )

    result = run_action_task_worker("act_worker", session_factory=session_factory)

    assert result["status"] == "uncertain"
    with session_factory() as session:
        assert session.get(ActionRun, "act_worker").status == "uncertain"
        assert session.get(AssetActionLease, "asset_worker").state == "uncertain"


def test_delayed_action_message_does_not_execute_an_already_uncertain_action(monkeypatch) -> None:
    import center.backend.app.worker.actions as actions

    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with session_factory() as session:
        _seed_action(session)
        session.get(ActionRun, "act_worker").status = "uncertain"
        session.commit()

    monkeypatch.setattr(
        actions,
        "_build_playbook_executor",
        lambda *_args, **_kwargs: pytest.fail("uncertain action must not execute"),
    )

    assert run_action_task_worker("act_worker", session_factory=session_factory) == {
        "action_run_id": "act_worker",
        "status": "uncertain",
    }


def test_persisted_naive_sqlite_lease_timestamp_is_compared_as_utc() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with session_factory() as session:
        session.add(
            ActionRun(
                action_run_id="act_owner",
                approval_request_id="apr_owner",
                status="running",
            )
        )
        session.commit()
        _acquire_asset_leases(session, "act_owner", ["asset_worker"])

    with session_factory() as session:
        session.add(
            ActionRun(
                action_run_id="act_contender",
                approval_request_id="apr_contender",
                status="running",
            )
        )
        session.commit()
        with pytest.raises(ValueError, match="is locked"):
            _acquire_asset_leases(session, "act_contender", ["asset_worker"])


def test_uncertain_lease_never_expires_until_manual_reconciliation() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with session_factory() as session:
        session.add_all(
            [
                ActionRun(
                    action_run_id="act_uncertain_owner",
                    approval_request_id="apr_owner",
                    status="uncertain",
                ),
                AssetActionLease(
                    asset_id="asset_worker",
                    action_run_id="act_uncertain_owner",
                    lease_token="uncertain-token",
                    fence_token=1,
                    state="uncertain",
                    expires_at=datetime.now(timezone.utc) - timedelta(days=1),
                    heartbeat_at=datetime.now(timezone.utc) - timedelta(days=1),
                ),
                ActionRun(
                    action_run_id="act_contender",
                    approval_request_id="apr_contender",
                    status="running",
                ),
            ]
        )
        session.commit()

        with pytest.raises(ValueError, match="is locked"):
            _acquire_asset_leases(session, "act_contender", ["asset_worker"])
