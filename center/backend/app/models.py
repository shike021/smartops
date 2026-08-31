from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

from center.backend.app.agents.contracts import (
    AGENT_SESSION_STATUSES,
    AGENT_TASK_STATUSES,
    AGENT_TYPES,
    ensure_safe_runtime_payload,
)


class Base(DeclarativeBase):
    pass


ACTIVE_COLLECTION_RUN_INDEX_NAME = "uq_collection_runs_one_active_per_job"
ACTIVE_COLLECTION_RUN_INDEX_PREDICATE = "status IN ('queued', 'running')"
SCHEDULED_WEEKLY_REPORT_INDEX_NAME = "uq_weekly_reports_scheduled_week"
SCHEDULED_WEEKLY_REPORT_INDEX_PREDICATE = "generation_source = 'scheduler'"


def _agent_utcnow() -> datetime:
    return datetime.now(timezone.utc)


class RuntimeSafeJSON(TypeDecorator):
    """JSON storage that never accepts credentials or other secret-bearing fields."""

    impl = JSON
    cache_ok = True

    def process_bind_param(self, value, dialect):
        ensure_safe_runtime_payload(value)
        return value


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(32), default="system_admin", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class AuthSession(Base):
    __tablename__ = "auth_sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class Role(Base):
    __tablename__ = "roles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    permissions: Mapped[dict] = mapped_column(JSON, default=dict)


class AssetPlatform(Base):
    __tablename__ = "asset_platforms"

    platform_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    protocols: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    default_port: Mapped[int | None] = mapped_column(Integer)
    field_schema: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    capability_level: Mapped[str] = mapped_column(String(32), nullable=False)
    builtin: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class AssetNode(Base):
    __tablename__ = "asset_nodes"

    node_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    parent_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("asset_nodes.node_id"))
    path: Mapped[str] = mapped_column(String(1024), nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class Asset(Base):
    __tablename__ = "assets"

    asset_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    hostname: Mapped[str] = mapped_column(String(255), nullable=False)
    ip: Mapped[str] = mapped_column(String(64), nullable=False)
    ssh_port: Mapped[int] = mapped_column(Integer, default=22, nullable=False)
    asset_type: Mapped[str] = mapped_column(String(64), nullable=False)
    os_type: Mapped[str] = mapped_column(String(64), default="linux")
    credential_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("credentials.credential_id"))
    platform_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("asset_platforms.platform_id"))
    node_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("asset_nodes.node_id"))
    tags: Mapped[list] = mapped_column(JSON, default=list)
    health_status: Mapped[str] = mapped_column(String(32), default="unknown")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class Credential(Base):
    __tablename__ = "credentials"

    credential_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    username: Mapped[str] = mapped_column(String(255), nullable=False)
    auth_type: Mapped[str] = mapped_column(String(32), nullable=False)
    encrypted_secret: Mapped[str] = mapped_column(Text, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class AssetCredentialBinding(Base):
    __tablename__ = "asset_credential_bindings"
    __table_args__ = (
        UniqueConstraint("asset_id", "credential_id", "protocol", "purpose", name="uq_asset_credential_binding"),
        Index(
            "uq_asset_credential_binding_default",
            "asset_id",
            "protocol",
            unique=True,
            postgresql_where=text("is_default"),
            sqlite_where=text("is_default = 1"),
        ),
    )

    binding_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    asset_id: Mapped[str] = mapped_column(String(64), ForeignKey("assets.asset_id"), nullable=False)
    credential_id: Mapped[str] = mapped_column(String(64), ForeignKey("credentials.credential_id"), nullable=False)
    protocol: Mapped[str] = mapped_column(String(32), nullable=False)
    purpose: Mapped[str] = mapped_column(String(64), nullable=False, default="default")
    username_override: Mapped[str | None] = mapped_column(String(255))
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class AssetDiscoveryJob(Base):
    __tablename__ = "asset_discovery_jobs"
    __table_args__ = (
        Index("ix_asset_discovery_jobs_status_enqueued", "status", "last_enqueued_at"),
        Index("ix_asset_discovery_jobs_batch", "batch_id", "created_at"),
    )

    job_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    batch_id: Mapped[str] = mapped_column(String(64), nullable=False)
    asset_id: Mapped[str] = mapped_column(String(64), ForeignKey("assets.asset_id"), nullable=False)
    credential_id: Mapped[str] = mapped_column(String(64), ForeignKey("credentials.credential_id"), nullable=False)
    binding_id: Mapped[str] = mapped_column(String(64), nullable=False)
    requested_port: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="queued")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=2)
    last_enqueued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[str | None] = mapped_column(String(64))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    detected_protocol: Mapped[str | None] = mapped_column(String(32))
    detected_port: Mapped[int | None] = mapped_column(Integer)
    detected_os_family: Mapped[str | None] = mapped_column(String(64))
    detected_os_name: Mapped[str | None] = mapped_column(String(128))
    detected_os_version: Mapped[str | None] = mapped_column(String(128))
    failure_category: Mapped[str | None] = mapped_column(String(64))
    attempt_summary: Mapped[list] = mapped_column(RuntimeSafeJSON(), default=list, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_agent_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_agent_utcnow, onupdate=_agent_utcnow, nullable=False
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AssetEndpoint(Base):
    __tablename__ = "asset_endpoints"
    __table_args__ = (
        UniqueConstraint("asset_id", "protocol", "port", name="uq_asset_endpoint_protocol_port"),
    )

    endpoint_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    asset_id: Mapped[str] = mapped_column(String(64), ForeignKey("assets.asset_id"), nullable=False)
    protocol: Mapped[str] = mapped_column(String(32), nullable=False)
    port: Mapped[int] = mapped_column(Integer, nullable=False)
    tls: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="verified")
    details: Mapped[dict] = mapped_column(RuntimeSafeJSON(), default=dict, nullable=False)
    detected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_agent_utcnow, nullable=False)


class AssetImport(Base):
    __tablename__ = "asset_imports"

    import_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    mode: Mapped[str] = mapped_column(String(16), nullable=False)
    rows: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    summary: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    file_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    creator_username: Mapped[str | None] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    committed_at: Mapped[datetime | None] = mapped_column(DateTime)
    committed_asset_ids: Mapped[list] = mapped_column(JSON, default=list, nullable=False)


class CollectionJob(Base):
    __tablename__ = "collection_jobs"

    job_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    asset_ids: Mapped[list] = mapped_column(JSON, default=list)
    template_id: Mapped[str] = mapped_column(String(128), nullable=False)
    schedule: Mapped[str] = mapped_column(String(128), default="manual")
    timezone: Mapped[str] = mapped_column(String(64), default="Asia/Shanghai", nullable=False)
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class CollectionRun(Base):
    __tablename__ = "collection_runs"
    __table_args__ = (
        Index(
            ACTIVE_COLLECTION_RUN_INDEX_NAME,
            "job_id",
            unique=True,
            postgresql_where=text(ACTIVE_COLLECTION_RUN_INDEX_PREDICATE),
            sqlite_where=text(ACTIVE_COLLECTION_RUN_INDEX_PREDICATE),
        ),
        Index("uq_collection_runs_agent_task_id", "agent_task_id", unique=True),
        Index("uq_collection_runs_agent_event_id", "agent_event_id", unique=True),
    )

    run_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    job_id: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    trigger_source: Mapped[str] = mapped_column(String(32), default="manual", nullable=False)
    total_assets: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    success_assets: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failed_assets: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error_summary: Mapped[str | None] = mapped_column(Text)
    last_enqueued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[str | None] = mapped_column(String(64))
    agent_task_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("agent_tasks.task_id"),
    )
    agent_event_id: Mapped[str | None] = mapped_column(String(64))
    agent_event_published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    requested_checks: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    asset_results: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    evidence_refs: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class LogEvent(Base):
    __tablename__ = "log_events"
    __table_args__ = (
        Index("ix_log_events_collection_run_id", "collection_run_id"),
    )

    event_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    collection_run_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("collection_runs.run_id"),
    )
    asset_id: Mapped[str] = mapped_column(String(64), ForeignKey("assets.asset_id"))
    source_type: Mapped[str] = mapped_column(String(64), nullable=False)
    timestamp: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    severity: Mapped[str] = mapped_column(String(32), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(128), nullable=False)
    raw_block_path: Mapped[str | None] = mapped_column(String(512))


class Incident(Base):
    __tablename__ = "incidents"

    incident_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    severity: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    asset_ids: Mapped[list] = mapped_column(JSON, default=list)
    evidence: Mapped[dict] = mapped_column(JSON, default=dict)
    evidence_revision: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime)


class AIAnalysisRecord(Base):
    __tablename__ = "ai_analysis_records"
    __table_args__ = (
        Index("ix_ai_analysis_records_incident_final", "incident_id", "evidence_revision", "is_final"),
        Index("uq_ai_analysis_records_request_id", "request_id", unique=True),
        Index("uq_ai_analysis_records_agent_task_id", "agent_task_id", unique=True),
    )

    analysis_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    incident_id: Mapped[str] = mapped_column(String(64), ForeignKey("incidents.incident_id"))
    data_policy: Mapped[str] = mapped_column(String(64), nullable=False)
    request_audit: Mapped[dict] = mapped_column(JSON, default=dict)
    response_payload: Mapped[dict] = mapped_column(JSON, default=dict)
    agent_task_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("agent_tasks.task_id"))
    evidence_revision: Mapped[int | None] = mapped_column(Integer)
    diagnosis_round: Mapped[int | None] = mapped_column(Integer)
    request_id: Mapped[str | None] = mapped_column(String(128))
    is_final: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    prompt_version: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class ApprovalRequest(Base):
    __tablename__ = "approval_requests"

    approval_request_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    incident_id: Mapped[str] = mapped_column(String(64), nullable=False)
    playbook_id: Mapped[str | None] = mapped_column(String(128))
    capability_id: Mapped[str | None] = mapped_column(String(128))
    risk_level: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    channel_id: Mapped[str] = mapped_column(String(128), nullable=False)
    approval_group: Mapped[str] = mapped_column(String(128), nullable=False)
    requested_by_user_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("users.id"))
    decided_by_user_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("users.id"))
    agent_task_id: Mapped[str | None] = mapped_column(String(64))
    plan_id: Mapped[str | None] = mapped_column(String(64))
    plan_hash: Mapped[str | None] = mapped_column(String(64))
    policy_version: Mapped[str | None] = mapped_column(String(64))
    policy_hash: Mapped[str | None] = mapped_column(String(64))
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    # 审批时冻结的执行快照，包含工具定义、参数和计划哈希，供执行 Agent 重验
    action_snapshot: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)


class ActionRun(Base):
    __tablename__ = "action_runs"

    action_run_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    approval_request_id: Mapped[str] = mapped_column(String(64), nullable=False)
    session_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("agent_sessions.session_id"))
    plan_id: Mapped[str | None] = mapped_column(String(64))
    grant_id: Mapped[str | None] = mapped_column(String(64))
    agent_task_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("agent_tasks.task_id"))
    # status: queued → running → success/failed/uncertain/cancelled
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    stdout: Mapped[str | None] = mapped_column(Text)
    stderr: Mapped[str | None] = mapped_column(Text)
    exit_code: Mapped[int | None] = mapped_column(Integer)
    verification_result: Mapped[dict] = mapped_column(JSON, default=dict)
    result_summary: Mapped[dict] = mapped_column(RuntimeSafeJSON(), default=dict, nullable=False)
    output_redacted: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class AssetActionLease(Base):
    """资产写租约 —— 保证同一资产在同一时间只有一个写操作在执行。

    以 asset_id 为主键，利用行级锁保证并发安全。
    fence_token 单调递增，执行前 CAS 校验防止重入。
    state=uncertain 时资产进入隔离态，禁止自动重试，需管理员手动恢复。
    """

    __tablename__ = "asset_action_leases"

    asset_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    action_run_id: Mapped[str] = mapped_column(String(64), nullable=False)
    lease_token: Mapped[str] = mapped_column(String(64), nullable=False)
    fence_token: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # state: active / uncertain / released
    state: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    heartbeat_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class WeeklyReport(Base):
    __tablename__ = "weekly_reports"
    __table_args__ = (
        Index(
            SCHEDULED_WEEKLY_REPORT_INDEX_NAME,
            "week_start",
            unique=True,
            sqlite_where=text(SCHEDULED_WEEKLY_REPORT_INDEX_PREDICATE),
            postgresql_where=text(SCHEDULED_WEEKLY_REPORT_INDEX_PREDICATE),
        ),
    )

    report_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    week_start: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    week_end: Mapped[datetime | None] = mapped_column(DateTime)
    health_score: Mapped[int] = mapped_column(Integer, nullable=False)
    content_markdown: Mapped[str] = mapped_column(Text, nullable=False)
    content_html: Mapped[str] = mapped_column(Text, default="", nullable=False)
    stats: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    generation_status: Mapped[str] = mapped_column(String(32), default="completed", nullable=False)
    generation_source: Mapped[str] = mapped_column(String(32), default="manual", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class SMTPConfiguration(Base):
    __tablename__ = "smtp_configurations"

    config_id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    host: Mapped[str] = mapped_column(String(255), nullable=False)
    port: Mapped[int] = mapped_column(Integer, nullable=False)
    tls_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="starttls")
    username: Mapped[str | None] = mapped_column(String(255))
    encrypted_password: Mapped[str | None] = mapped_column(Text)
    sender: Mapped[str] = mapped_column(String(320), nullable=False)
    reply_to: Mapped[str | None] = mapped_column(String(320))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class EmailOutboxDelivery(Base):
    __tablename__ = "email_outbox_deliveries"

    delivery_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    recipients: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    subject: Mapped[str] = mapped_column(String(255), nullable=False)
    body_text: Mapped[str] = mapped_column(Text, nullable=False)
    body_html: Mapped[str | None] = mapped_column(Text)
    idempotency_key: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow, nullable=False)
    last_error_type: Mapped[str | None] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow, nullable=False)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class NotificationPolicyConfiguration(Base):
    __tablename__ = "notification_policy_configurations"

    config_id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    recipient_groups: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    event_groups: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    enabled_events: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class IMChannel(Base):
    __tablename__ = "im_channels"

    channel_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    channel_type: Mapped[str] = mapped_column(String(32), nullable=False)
    webhook_url_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    signing_secret_encrypted: Mapped[str | None] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class DirectIMConnection(Base):
    __tablename__ = "direct_im_connections"

    connection_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    platform: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    config_encrypted: Mapped[str | None] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    last_error: Mapped[str | None] = mapped_column(String(512))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class DirectIMUserBinding(Base):
    __tablename__ = "direct_im_user_bindings"
    __table_args__ = (
        UniqueConstraint("connection_id", "user_id", name="uq_direct_im_binding_connection_user"),
        UniqueConstraint("connection_id", "external_user_id", name="uq_direct_im_binding_connection_external_user"),
    )

    binding_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    connection_id: Mapped[str] = mapped_column(String(64), ForeignKey("direct_im_connections.connection_id"), nullable=False)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    external_user_id: Mapped[str | None] = mapped_column(String(255))
    external_display_name: Mapped[str | None] = mapped_column(String(255))
    last_context_token_encrypted: Mapped[str | None] = mapped_column(Text)
    bind_code_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    code_expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    activated_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class DirectIMMessageReceipt(Base):
    __tablename__ = "direct_im_message_receipts"
    __table_args__ = (UniqueConstraint("connection_id", "event_id", name="uq_direct_im_message_receipt_event"),)

    receipt_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    connection_id: Mapped[str] = mapped_column(String(64), ForeignKey("direct_im_connections.connection_id"), nullable=False)
    event_id: Mapped[str] = mapped_column(String(255), nullable=False)
    sender_id: Mapped[str] = mapped_column(String(255), nullable=False)
    response_payload: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)


class DirectIMOutboundDelivery(Base):
    __tablename__ = "direct_im_outbound_deliveries"
    __table_args__ = (UniqueConstraint("idempotency_key", name="uq_direct_im_outbound_delivery_idempotency"),)

    delivery_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    connection_id: Mapped[str] = mapped_column(String(64), ForeignKey("direct_im_connections.connection_id"), nullable=False)
    binding_id: Mapped[str] = mapped_column(String(64), ForeignKey("direct_im_user_bindings.binding_id"), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_error: Mapped[str | None] = mapped_column(String(512))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime)


class NotificationOutboxEvent(Base):
    __tablename__ = "notification_outbox_events"
    __table_args__ = (
        UniqueConstraint(
            "incident_id",
            "source_run_id",
            "event_kind",
            "severity",
            name="uq_notification_outbox_event_identity",
        ),
    )

    event_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    incident_id: Mapped[str] = mapped_column(String(64), ForeignKey("incidents.incident_id"), nullable=False)
    source_run_id: Mapped[str] = mapped_column(String(64), ForeignKey("collection_runs.run_id"), nullable=False)
    event_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    severity: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow, nullable=False)


class NotificationOutboxDelivery(Base):
    __tablename__ = "notification_outbox_deliveries"
    __table_args__ = (
        UniqueConstraint("event_id", "channel_id", name="uq_notification_outbox_delivery_event_channel"),
        Index("ix_notification_outbox_deliveries_status_updated", "status", "updated_at"),
    )

    delivery_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    event_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("notification_outbox_events.event_id"),
        nullable=False,
    )
    channel_id: Mapped[str] = mapped_column(String(64), ForeignKey("im_channels.channel_id"), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_error_type: Mapped[str | None] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow, nullable=False)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LicenseStatus(Base):
    __tablename__ = "license_status"

    installation_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    license_id: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime)
    token_payload: Mapped[dict] = mapped_column(JSON, default=dict)
    encrypted_license_token: Mapped[str | None] = mapped_column(Text)


class SystemAuditLog(Base):
    __tablename__ = "system_audit_logs"

    audit_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_type: Mapped[str] = mapped_column(String(128), nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    actor_id: Mapped[str | None] = mapped_column(String(128))
    actor_name: Mapped[str] = mapped_column(String(128), default="系统", nullable=False)
    actor_role: Mapped[str | None] = mapped_column(String(32))
    source: Mapped[str] = mapped_column(String(32), default="legacy", nullable=False)
    request_id: Mapped[str | None] = mapped_column(String(128))
    action: Mapped[str | None] = mapped_column(String(128))
    object_type: Mapped[str | None] = mapped_column(String(64))
    object_id: Mapped[str | None] = mapped_column(String(128))
    result: Mapped[str] = mapped_column(String(32), default="neutral", nullable=False)
    risk_level: Mapped[str | None] = mapped_column(String(16))
    source_ip: Mapped[str | None] = mapped_column(String(64))
    summary: Mapped[str | None] = mapped_column(String(512))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class AgentSession(Base):
    __tablename__ = "agent_sessions"
    __table_args__ = (
        Index("ix_agent_sessions_incident_status", "incident_id", "status"),
        CheckConstraint("substr(session_id, 1, 4) = 'ags_'", name="ck_agent_sessions_id_prefix"),
        CheckConstraint(
            f"status IN ({', '.join(repr(status) for status in AGENT_SESSION_STATUSES)})",
            name="ck_agent_sessions_status",
        ),
    )

    session_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(64), nullable=False)
    goal: Mapped[str] = mapped_column(Text, nullable=False)
    trigger_source: Mapped[str] = mapped_column(String(64), nullable=False)
    incident_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("incidents.incident_id"))
    asset_ids: Mapped[list] = mapped_column(RuntimeSafeJSON(), default=list, nullable=False)
    evidence_revision: Mapped[int | None] = mapped_column(Integer)
    runtime_mode: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="created")
    risk_level: Mapped[str | None] = mapped_column(String(16))
    step_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    model_call_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_event_sequence: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_agent_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_agent_utcnow, onupdate=_agent_utcnow
    )
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ExecutionTask(Base):
    """Operator-created task planned by managed AI and gated by approval."""

    __tablename__ = "execution_tasks"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_execution_tasks_idempotency_key"),
        Index("ix_execution_tasks_status_created", "status", "created_at"),
    )

    execution_task_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    asset_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("assets.asset_id"))
    asset_resolution: Mapped[str | None] = mapped_column(String(32))
    objective: Mapped[str | None] = mapped_column(Text)
    details: Mapped[list] = mapped_column(RuntimeSafeJSON(), default=list, nullable=False)
    playbook_id: Mapped[str | None] = mapped_column(String(128))
    capability_id: Mapped[str | None] = mapped_column(String(128))
    risk_level: Mapped[str | None] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="planning")
    approval_request_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("approval_requests.approval_request_id")
    )
    agent_session_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("agent_sessions.session_id")
    )
    requested_by_user_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("users.id"))
    current_phase: Mapped[str] = mapped_column(String(32), nullable=False, default="planning")
    active_plan_id: Mapped[str | None] = mapped_column(String(64))
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    last_event_sequence: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failure_category: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_agent_utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_agent_utcnow, onupdate=_agent_utcnow
    )


class AgentCodexRun(Base):
    __tablename__ = "agent_codex_runs"
    __table_args__ = (
        UniqueConstraint(
            "execution_task_id",
            "phase",
            "context_hash",
            name="uq_agent_codex_runs_task_phase_context",
        ),
        Index("ix_agent_codex_runs_task_created", "execution_task_id", "created_at"),
    )

    codex_run_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    execution_task_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("execution_tasks.execution_task_id"), nullable=False
    )
    session_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("agent_sessions.session_id"))
    agent_task_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("agent_tasks.task_id"))
    phase: Mapped[str] = mapped_column(String(32), nullable=False)
    thread_id: Mapped[str | None] = mapped_column(String(128))
    turn_id: Mapped[str | None] = mapped_column(String(128))
    model_alias: Mapped[str] = mapped_column(String(128), nullable=False)
    context_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="created")
    token_usage: Mapped[dict] = mapped_column(RuntimeSafeJSON(), default=dict, nullable=False)
    error_category: Mapped[str | None] = mapped_column(String(64))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_agent_utcnow
    )


class ExecutionPlanSnapshot(Base):
    __tablename__ = "execution_plan_snapshots"
    __table_args__ = (
        UniqueConstraint(
            "execution_task_id",
            "plan_version",
            name="uq_execution_plan_snapshots_task_version",
        ),
        UniqueConstraint(
            "execution_task_id",
            "context_hash",
            name="uq_execution_plan_snapshots_task_context",
        ),
        Index("ix_execution_plan_snapshots_task_created", "execution_task_id", "created_at"),
    )

    plan_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    execution_task_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("execution_tasks.execution_task_id"), nullable=False
    )
    plan_version: Mapped[int] = mapped_column(Integer, nullable=False)
    plan_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    objective: Mapped[str] = mapped_column(Text, nullable=False)
    asset_ids: Mapped[list] = mapped_column(RuntimeSafeJSON(), default=list, nullable=False)
    steps: Mapped[list] = mapped_column(RuntimeSafeJSON(), default=list, nullable=False)
    tool_intents: Mapped[list] = mapped_column(RuntimeSafeJSON(), default=list, nullable=False)
    command_scope: Mapped[dict] = mapped_column(RuntimeSafeJSON(), default=dict, nullable=False)
    required_privilege: Mapped[str] = mapped_column(String(32), nullable=False)
    expected_results: Mapped[list] = mapped_column(RuntimeSafeJSON(), default=list, nullable=False)
    verification_rules: Mapped[list] = mapped_column(RuntimeSafeJSON(), default=list, nullable=False)
    stop_conditions: Mapped[list] = mapped_column(RuntimeSafeJSON(), default=list, nullable=False)
    evidence_revision: Mapped[int | None] = mapped_column(Integer)
    context_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_by_run_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("agent_codex_runs.codex_run_id")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_agent_utcnow
    )


class RiskAssessment(Base):
    __tablename__ = "risk_assessments"
    __table_args__ = (
        UniqueConstraint(
            "execution_task_id",
            "plan_hash",
            "policy_hash",
            name="uq_risk_assessments_task_plan_policy",
        ),
        Index("ix_risk_assessments_task_created", "execution_task_id", "created_at"),
        CheckConstraint(
            "suggested_risk IN ('R0', 'R1', 'R2', 'R3')",
            name="ck_risk_assessments_suggested_risk",
        ),
        CheckConstraint(
            "effective_risk IN ('R0', 'R1', 'R2', 'R3')",
            name="ck_risk_assessments_effective_risk",
        ),
    )

    risk_assessment_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    execution_task_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("execution_tasks.execution_task_id"), nullable=False
    )
    plan_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("execution_plan_snapshots.plan_id"), nullable=False
    )
    plan_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    suggested_risk: Mapped[str] = mapped_column(String(16), nullable=False)
    effective_risk: Mapped[str] = mapped_column(String(16), nullable=False)
    proposal: Mapped[dict] = mapped_column(RuntimeSafeJSON(), default=dict, nullable=False)
    factors: Mapped[dict] = mapped_column(RuntimeSafeJSON(), default=dict, nullable=False)
    policy_version: Mapped[str] = mapped_column(String(64), nullable=False)
    policy_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    context_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_by_run_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("agent_codex_runs.codex_run_id")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_agent_utcnow
    )


class RiskPolicyVersion(Base):
    __tablename__ = "risk_policy_versions"
    __table_args__ = (
        Index(
            "uq_risk_policy_versions_one_draft",
            "status",
            unique=True,
            postgresql_where=text("status = 'draft'"),
            sqlite_where=text("status = 'draft'"),
        ),
        Index(
            "uq_risk_policy_versions_one_published",
            "status",
            unique=True,
            postgresql_where=text("status = 'published'"),
            sqlite_where=text("status = 'published'"),
        ),
        CheckConstraint(
            "status IN ('draft', 'published', 'superseded')",
            name="ck_risk_policy_versions_status",
        ),
        CheckConstraint("version_number >= 2", name="ck_risk_policy_versions_version_number"),
    )

    policy_version: Mapped[str] = mapped_column(String(64), primary_key=True)
    version_number: Mapped[int] = mapped_column(Integer, nullable=False, unique=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    document: Mapped[dict] = mapped_column(RuntimeSafeJSON(), default=dict, nullable=False)
    policy_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_by_user_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("users.id"))
    published_by_user_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_agent_utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_agent_utcnow, onupdate=_agent_utcnow
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ExecutionGrant(Base):
    __tablename__ = "execution_grants"
    __table_args__ = (
        UniqueConstraint("grant_hash", name="uq_execution_grants_hash"),
        Index("ix_execution_grants_task_status", "execution_task_id", "status"),
        CheckConstraint(
            "status IN ('active', 'consumed', 'revoked', 'expired')",
            name="ck_execution_grants_status",
        ),
    )

    grant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    execution_task_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("execution_tasks.execution_task_id"), nullable=False
    )
    plan_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("execution_plan_snapshots.plan_id"), nullable=False
    )
    plan_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    risk_assessment_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("risk_assessments.risk_assessment_id")
    )
    asset_ids: Mapped[list] = mapped_column(RuntimeSafeJSON(), default=list, nullable=False)
    allowed_tools: Mapped[list] = mapped_column(RuntimeSafeJSON(), default=list, nullable=False)
    allowed_commands: Mapped[list] = mapped_column(RuntimeSafeJSON(), default=list, nullable=False)
    allowed_paths: Mapped[list] = mapped_column(RuntimeSafeJSON(), default=list, nullable=False)
    allowed_network_targets: Mapped[list] = mapped_column(RuntimeSafeJSON(), default=list, nullable=False)
    max_privilege: Mapped[str] = mapped_column(String(32), nullable=False)
    max_tool_calls: Mapped[int] = mapped_column(Integer, nullable=False)
    tool_call_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_agent_utcnow
    )
    issued_by: Mapped[str] = mapped_column(String(128), nullable=False)
    approval_request_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("approval_requests.approval_request_id")
    )
    grant_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_agent_utcnow
    )


class AgentSupervisorState(Base):
    __tablename__ = "agent_supervisor_states"
    __table_args__ = (
        CheckConstraint("diagnosis_round >= 0", name="ck_agent_supervisor_diagnosis_round_nonnegative"),
        CheckConstraint(
            "max_diagnosis_rounds >= 0",
            name="ck_agent_supervisor_max_diagnosis_rounds_nonnegative",
        ),
        CheckConstraint(
            "diagnosis_round <= max_diagnosis_rounds",
            name="ck_agent_supervisor_diagnosis_round_bounded",
        ),
        CheckConstraint(
            "last_consumed_event_sequence >= 0",
            name="ck_agent_supervisor_event_sequence_nonnegative",
        ),
        CheckConstraint("version > 0", name="ck_agent_supervisor_version_positive"),
    )

    session_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("agent_sessions.session_id"), primary_key=True
    )
    workflow_kind: Mapped[str] = mapped_column(String(64), nullable=False)
    stage: Mapped[str] = mapped_column(String(64), nullable=False)
    diagnosis_round: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_diagnosis_rounds: Mapped[int] = mapped_column(Integer, nullable=False, default=2)
    pending_task_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("agent_tasks.task_id"))
    last_consumed_event_sequence: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_agent_utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_agent_utcnow, onupdate=_agent_utcnow
    )


class AgentConversationLink(Base):
    """One-to-one mapping from an IM channel conversation to an AgentSession.

    Identity for the Interaction Agent and approval decisions comes only from
    ``local_user_id`` — never from message nickname, QQ/WeChat id, or the model.
    """

    __tablename__ = "agent_conversation_links"
    __table_args__ = (
        UniqueConstraint(
            "channel_connection_id",
            "external_user_id",
            name="uq_agent_conversation_link_channel_user",
        ),
    )

    link_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    channel_connection_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("direct_im_connections.connection_id"), nullable=False
    )
    external_user_id: Mapped[str] = mapped_column(String(255), nullable=False)
    local_user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id"), nullable=False
    )
    agent_session_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("agent_sessions.session_id"), nullable=False
    )
    last_message_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_agent_utcnow
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_agent_utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_agent_utcnow, onupdate=_agent_utcnow
    )


class AgentTask(Base):
    __tablename__ = "agent_tasks"
    __table_args__ = (
        Index("ix_agent_tasks_dispatch", "status", "next_attempt_at"),
        UniqueConstraint("task_id", "session_id", name="uq_agent_tasks_task_session"),
        CheckConstraint("substr(task_id, 1, 7) = 'agtask_'", name="ck_agent_tasks_id_prefix"),
        CheckConstraint(
            f"agent_type IN ({', '.join(repr(agent_type) for agent_type in AGENT_TYPES)})",
            name="ck_agent_tasks_agent_type",
        ),
        CheckConstraint(
            f"status IN ({', '.join(repr(status) for status in AGENT_TASK_STATUSES)})",
            name="ck_agent_tasks_status",
        ),
    )

    task_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(64), ForeignKey("agent_sessions.session_id"), nullable=False)
    agent_type: Mapped[str] = mapped_column(String(32), nullable=False)
    objective: Mapped[str] = mapped_column(Text, nullable=False)
    input_refs: Mapped[dict] = mapped_column(RuntimeSafeJSON(), default=dict, nullable=False)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="queued")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_enqueued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[str | None] = mapped_column(String(64))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_category: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_agent_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_agent_utcnow, onupdate=_agent_utcnow
    )


class AgentStep(Base):
    __tablename__ = "agent_steps"
    __table_args__ = (
        Index("ix_agent_steps_session_created", "session_id", "created_at"),
        ForeignKeyConstraint(
            ["task_id", "session_id"],
            ["agent_tasks.task_id", "agent_tasks.session_id"],
            name="fk_agent_steps_task_session",
        ),
        CheckConstraint("substr(step_id, 1, 7) = 'agstep_'", name="ck_agent_steps_id_prefix"),
        CheckConstraint(
            f"agent_type IN ({', '.join(repr(agent_type) for agent_type in AGENT_TYPES)})",
            name="ck_agent_steps_agent_type",
        ),
    )

    step_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(64), ForeignKey("agent_sessions.session_id"), nullable=False)
    task_id: Mapped[str] = mapped_column(String(64), ForeignKey("agent_tasks.task_id"), nullable=False)
    agent_type: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    input_summary: Mapped[dict] = mapped_column(RuntimeSafeJSON(), default=dict, nullable=False)
    decision: Mapped[dict] = mapped_column(RuntimeSafeJSON(), default=dict, nullable=False)
    output_summary: Mapped[dict] = mapped_column(RuntimeSafeJSON(), default=dict, nullable=False)
    model_workload: Mapped[str | None] = mapped_column(String(64))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_agent_utcnow)


class AgentEvent(Base):
    __tablename__ = "agent_events"
    __table_args__ = (
        UniqueConstraint("session_id", "sequence", name="uq_agent_events_session_sequence"),
        Index("ix_agent_events_session_sequence", "session_id", "sequence"),
        CheckConstraint("substr(event_id, 1, 6) = 'agevt_'", name="ck_agent_events_id_prefix"),
        CheckConstraint("sequence > 0", name="ck_agent_events_sequence_positive"),
        CheckConstraint(
            f"producer IN ({', '.join(repr(agent_type) for agent_type in AGENT_TYPES)})",
            name="ck_agent_events_producer",
        ),
    )

    event_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(64), ForeignKey("agent_sessions.session_id"), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    event_type: Mapped[str] = mapped_column(String(128), nullable=False)
    producer: Mapped[str] = mapped_column(String(32), nullable=False)
    payload: Mapped[dict] = mapped_column(RuntimeSafeJSON(), default=dict, nullable=False)
    correlation_id: Mapped[str] = mapped_column(String(128), nullable=False)
    causation_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_agent_utcnow)


class AssetMemory(Base):
    __tablename__ = "asset_memories"
    __table_args__ = (
        Index("ix_asset_memories_asset_category", "asset_id", "category"),
        Index("ix_asset_memories_asset_created", "asset_id", "created_at"),
        CheckConstraint(
            "category IN ('diagnosis_summary', 'verified_fact', 'verified_action', 'observation_note')",
            name="ck_asset_memories_category",
        ),
        CheckConstraint(
            "confidence >= 0 AND confidence <= 1",
            name="ck_asset_memories_confidence",
        ),
    )

    memory_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    asset_id: Mapped[str] = mapped_column(String(64), nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    confidence: Mapped[float] = mapped_column(nullable=False, default=0.5)
    source_session_id: Mapped[str] = mapped_column(String(64), nullable=False)
    source_object_type: Mapped[str] = mapped_column(String(64), nullable=False)
    source_object_id: Mapped[str] = mapped_column(String(64), nullable=False)
    verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    superseded_by: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_agent_utcnow
    )


class AgentToolCall(Base):
    __tablename__ = "agent_tool_calls"
    __table_args__ = (
        Index("ix_agent_tool_calls_step_created", "step_id", "created_at"),
        Index("uq_agent_tool_calls_idempotency_key", "idempotency_key", unique=True),
        CheckConstraint("substr(tool_call_id, 1, 5) = 'agtc_'", name="ck_agent_tool_calls_id_prefix"),
        CheckConstraint("risk_level IN ('R0', 'R1', 'R2', 'R3')", name="ck_agent_tool_calls_risk_level"),
    )

    tool_call_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    step_id: Mapped[str] = mapped_column(String(64), ForeignKey("agent_steps.step_id"), nullable=False)
    tool_name: Mapped[str] = mapped_column(String(128), nullable=False)
    tool_version: Mapped[str] = mapped_column(String(64), nullable=False)
    risk_level: Mapped[str] = mapped_column(String(16), nullable=False)
    input_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(255))
    output_summary: Mapped[dict] = mapped_column(RuntimeSafeJSON(), default=dict, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    audit_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("system_audit_logs.audit_id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_agent_utcnow)
