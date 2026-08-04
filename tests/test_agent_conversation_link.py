from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from center.backend.app.agents.contracts import new_agent_id
from center.backend.app.agents.repository import AgentRuntimeRepository
from center.backend.app.models import (
    AgentConversationLink,
    AgentSession,
    Base,
    DirectIMConnection,
    DirectIMUserBinding,
    User,
)


@pytest.fixture
def session() -> Session:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as database_session:
        database_session.add(
            DirectIMConnection(
                connection_id="conn_1",
                platform="qq",
                name="QQ 机器人",
                enabled=True,
            )
        )
        database_session.add(
            User(
                id=1,
                username="ops_user",
                password_hash="test-hash",
                role="operator",
            )
        )
        database_session.commit()
        yield database_session


def _user_session(session: Session) -> AgentSession:
    return AgentRuntimeRepository(session).create_session(
        kind="operator_conversation",
        goal="处理运维消息",
        trigger_source="im",
        runtime_mode="diagnosis",
    )


def _link(
    session: Session,
    *,
    link_id: str = "imcl_1",
    external_user_id: str = "qq_10001",
) -> AgentConversationLink:
    runtime_session = _user_session(session)
    return AgentConversationLink(
        link_id=link_id,
        channel_connection_id="conn_1",
        external_user_id=external_user_id,
        local_user_id=1,
        agent_session_id=runtime_session.session_id,
        last_message_at=datetime.now(timezone.utc),
    )


def test_link_round_trips(session: Session) -> None:
    link = _link(session)
    session.add(link)
    session.commit()

    loaded = session.get(AgentConversationLink, "imcl_1")
    assert loaded is not None
    assert loaded.channel_connection_id == "conn_1"
    assert loaded.external_user_id == "qq_10001"
    assert loaded.local_user_id == 1
    assert loaded.agent_session_id.startswith("ags_")


def test_channel_user_pair_is_unique(session: Session) -> None:
    session.add(_link(session, link_id="imcl_1"))
    session.commit()
    session.add(_link(session, link_id="imcl_2"))
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()


def test_distinct_external_users_use_distinct_links(session: Session) -> None:
    session.add(_link(session, link_id="imcl_1", external_user_id="qq_10001"))
    session.add(_link(session, link_id="imcl_2", external_user_id="qq_10002"))
    session.commit()
    assert session.scalar(select(AgentConversationLink).where(AgentConversationLink.link_id == "imcl_2")) is not None


def test_migration_upgrades_and_downgrades(tmp_path) -> None:
    from tests.test_alembic_migrations import _downgrade_center_revision, _upgrade, _upgrade_center_revision

    database_url = f"sqlite+pysqlite:///{tmp_path / 'conversation.db'}"
    _upgrade_center_revision(database_url, "d8f1c3a7b502")
    _upgrade("center", database_url)
    inspector = inspect(create_engine(database_url))
    assert "agent_conversation_links" in inspector.get_table_names()
    _downgrade_center_revision(database_url, "d8f1c3a7b502")
    inspector = inspect(create_engine(database_url))
    assert "agent_conversation_links" not in inspector.get_table_names()
