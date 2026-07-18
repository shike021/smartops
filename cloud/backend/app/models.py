from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, JSON, String, UniqueConstraint, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class CloudAdminUser(Base):
    __tablename__ = "cloud_admin_users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class CloudAuthSession(Base):
    __tablename__ = "cloud_auth_sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("cloud_admin_users.id"), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class Customer(Base):
    __tablename__ = "customers"

    customer_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class Partner(Base):
    __tablename__ = "partners"

    partner_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class License(Base):
    __tablename__ = "licenses"

    license_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    customer_id: Mapped[str] = mapped_column(String(64), nullable=False)
    partner_id: Mapped[str] = mapped_column(String(64), nullable=False)
    license_key_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    max_assets: Mapped[int] = mapped_column(Integer, nullable=False)
    enabled_features: Mapped[list] = mapped_column(JSON, default=list)
    allowed_modes: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    issued_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    grace_period_days: Mapped[int] = mapped_column(Integer, default=7)


class AIProvider(Base):
    __tablename__ = "ai_providers"

    provider_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    endpoint: Mapped[str] = mapped_column(String(1024), nullable=False)
    encrypted_api_key: Mapped[str] = mapped_column(String(4096), nullable=False)
    adapter_type: Mapped[str] = mapped_column(String(64), default="openai_compatible", nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    last_tested_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_test_status: Mapped[str] = mapped_column(String(32), default="unknown", nullable=False)
    last_test_latency_ms: Mapped[int | None] = mapped_column(Integer)
    last_test_error_category: Mapped[str | None] = mapped_column(String(64))
    consecutive_retryable_failures: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    circuit_open_until: Mapped[datetime | None] = mapped_column(DateTime)


class AIModel(Base):
    __tablename__ = "ai_models"
    __table_args__ = (
        UniqueConstraint("provider_id", "upstream_model_id", name="uq_ai_models_provider_upstream"),
        Index(
            "uq_ai_models_one_global_default",
            "is_global_default",
            unique=True,
            sqlite_where=text("is_global_default = 1"),
            postgresql_where=text("is_global_default"),
        ),
    )

    model_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    provider_id: Mapped[str] = mapped_column(ForeignKey("ai_providers.provider_id", ondelete="RESTRICT"), nullable=False)
    upstream_model_id: Mapped[str] = mapped_column(String(255), nullable=False)
    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    capabilities: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_global_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    last_tested_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_test_status: Mapped[str] = mapped_column(String(32), default="unknown", nullable=False)
    last_test_latency_ms: Mapped[int | None] = mapped_column(Integer)
    last_test_error_category: Mapped[str | None] = mapped_column(String(64))


class LicenseAIModel(Base):
    __tablename__ = "license_ai_models"
    __table_args__ = (
        Index(
            "uq_license_ai_models_one_default",
            "license_id",
            unique=True,
            sqlite_where=text("is_default = 1"),
            postgresql_where=text("is_default"),
        ),
    )

    license_id: Mapped[str] = mapped_column(ForeignKey("licenses.license_id", ondelete="RESTRICT"), primary_key=True)
    model_id: Mapped[str] = mapped_column(ForeignKey("ai_models.model_id", ondelete="RESTRICT"), primary_key=True)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)


class AIModelRoute(Base):
    __tablename__ = "ai_model_routes"

    route_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    workload: Mapped[str] = mapped_column(String(64), default="incident_analysis", nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)


class AIModelRouteTarget(Base):
    __tablename__ = "ai_model_route_targets"
    __table_args__ = (
        UniqueConstraint("route_id", "priority", name="uq_ai_model_route_targets_priority"),
    )

    route_id: Mapped[str] = mapped_column(ForeignKey("ai_model_routes.route_id", ondelete="RESTRICT"), primary_key=True)
    model_id: Mapped[str] = mapped_column(ForeignKey("ai_models.model_id", ondelete="RESTRICT"), primary_key=True)
    priority: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)


class LicenseAIModelRoute(Base):
    __tablename__ = "license_ai_model_routes"
    __table_args__ = (
        Index(
            "uq_license_ai_model_routes_one_default",
            "license_id",
            unique=True,
            sqlite_where=text("is_default = 1"),
            postgresql_where=text("is_default"),
        ),
    )

    license_id: Mapped[str] = mapped_column(ForeignKey("licenses.license_id", ondelete="RESTRICT"), primary_key=True)
    route_id: Mapped[str] = mapped_column(ForeignKey("ai_model_routes.route_id", ondelete="RESTRICT"), primary_key=True)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)


class AIUsageRecord(Base):
    __tablename__ = "ai_usage_records"

    request_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    license_id: Mapped[str] = mapped_column(String(64), nullable=False)
    installation_id: Mapped[str] = mapped_column(String(64), nullable=False)
    route_id: Mapped[str | None] = mapped_column(String(64))
    provider_id: Mapped[str | None] = mapped_column(String(64))
    model_id: Mapped[str | None] = mapped_column(String(64))
    result: Mapped[str] = mapped_column(String(32), nullable=False)
    status_category: Mapped[str] = mapped_column(String(64), nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer)
    completion_tokens: Mapped[int | None] = mapped_column(Integer)
    total_tokens: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)


class Installation(Base):
    __tablename__ = "installations"

    installation_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    license_id: Mapped[str] = mapped_column(String(64), nullable=False)
    customer_id: Mapped[str] = mapped_column(String(64), nullable=False)
    partner_id: Mapped[str] = mapped_column(String(64), nullable=False)
    machine_fingerprint_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    center_version: Mapped[str] = mapped_column(String(64), nullable=False)
    asset_count: Mapped[int] = mapped_column(Integer, default=0)
    enabled_features: Mapped[list] = mapped_column(JSON, default=list)
    first_activated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime)
    heartbeat_status: Mapped[str] = mapped_column(String(32), nullable=False)
    license_status: Mapped[str] = mapped_column(String(32), nullable=False)


class InstallationHeartbeat(Base):
    __tablename__ = "installation_heartbeats"

    heartbeat_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    installation_id: Mapped[str] = mapped_column(String(64), nullable=False)
    asset_count: Mapped[int] = mapped_column(Integer, nullable=False)
    center_version: Mapped[str] = mapped_column(String(64), nullable=False)
    enabled_features: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class PackageSignature(Base):
    __tablename__ = "package_signatures"

    package_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    package_type: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[str] = mapped_column(String(64), nullable=False)
    signature: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class CloudAuditLog(Base):
    __tablename__ = "cloud_audit_logs"

    audit_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_type: Mapped[str] = mapped_column(String(128), nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
