from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

from sqlalchemy import Inspector


@dataclass(frozen=True)
class SchemaContract:
    revision: str
    tables: Mapping[str, frozenset[str]]
    indexes: Mapping[str, frozenset[str]]

    def mismatch_details(self, inspector: Inspector) -> list[str]:
        existing_tables = set(inspector.get_table_names())
        missing_tables = sorted(set(self.tables) - existing_tables)
        missing_columns = {
            table_name: sorted(expected - {column["name"] for column in inspector.get_columns(table_name)})
            for table_name, expected in self.tables.items()
            if table_name in existing_tables
        }
        missing_columns = {table_name: columns for table_name, columns in missing_columns.items() if columns}
        missing_indexes = {
            table_name: sorted(expected - {index["name"] for index in inspector.get_indexes(table_name)})
            for table_name, expected in self.indexes.items()
            if table_name in existing_tables
        }
        missing_indexes = {table_name: indexes for table_name, indexes in missing_indexes.items() if indexes}
        details = []
        if missing_tables:
            details.append(f"missing tables: {', '.join(missing_tables)}")
        if missing_columns:
            details.append(
                "missing columns: " + "; ".join(f"{table} ({', '.join(columns)})" for table, columns in missing_columns.items())
            )
        if missing_indexes:
            details.append(
                "missing indexes: " + "; ".join(f"{table} ({', '.join(indexes)})" for table, indexes in missing_indexes.items())
            )
        return details


CENTER_LEGACY_FLOOR_REVISION = "7a38b0044507"
CENTER_CURRENT_BASELINE_REVISION = "54e9a15b0d3a"
CLOUD_CURRENT_BASELINE_REVISION = "ceb23b0084cb"


CENTER_CURRENT_TABLES = {
    "action_runs": frozenset({"action_run_id", "approval_request_id", "status", "stdout", "stderr", "exit_code", "verification_result"}),
    "ai_analysis_records": frozenset({"analysis_id", "incident_id", "data_policy", "request_audit", "response_payload", "created_at"}),
    "approval_requests": frozenset({"approval_request_id", "incident_id", "playbook_id", "risk_level", "status", "channel_id", "approval_group", "params"}),
    "assets": frozenset({"asset_id", "hostname", "ip", "ssh_port", "asset_type", "os_type", "credential_id", "tags", "health_status", "created_at"}),
    "auth_sessions": frozenset({"token_hash", "user_id", "expires_at", "created_at"}),
    "collection_jobs": frozenset({"job_id", "name", "asset_ids", "template_id", "schedule", "timezone", "next_run_at", "last_run_at", "enabled", "created_at"}),
    "collection_runs": frozenset({"run_id", "job_id", "status", "trigger_source", "total_assets", "success_assets", "failed_assets", "error_summary", "last_enqueued_at", "heartbeat_at", "lease_token", "started_at", "ended_at"}),
    "credentials": frozenset({"credential_id", "name", "username", "auth_type", "encrypted_secret"}),
    "im_channels": frozenset({"channel_id", "channel_type", "webhook_url_encrypted", "signing_secret_encrypted", "enabled"}),
    "incidents": frozenset({"incident_id", "title", "severity", "status", "asset_ids", "evidence"}),
    "license_status": frozenset({"installation_id", "license_id", "status", "last_heartbeat_at", "token_payload", "encrypted_license_token"}),
    "log_events": frozenset({"event_id", "asset_id", "source_type", "timestamp", "severity", "message", "fingerprint", "raw_block_path"}),
    "notification_outbox_deliveries": frozenset({"delivery_id", "event_id", "channel_id", "status", "attempts", "last_error_type", "created_at", "updated_at", "claimed_at", "delivered_at"}),
    "notification_outbox_events": frozenset({"event_id", "incident_id", "source_run_id", "event_kind", "severity", "created_at"}),
    "roles": frozenset({"id", "name", "permissions"}),
    "system_audit_logs": frozenset({"audit_id", "event_type", "payload", "created_at"}),
    "users": frozenset({"id", "username", "password_hash", "role", "is_active", "created_at"}),
    "weekly_reports": frozenset({"report_id", "week_start", "health_score", "content_markdown"}),
}

CENTER_LEGACY_TABLES = {
    table_name: columns - {
        "role",
        "ssh_port",
        "credential_id",
        "params",
        "verification_result",
        "encrypted_license_token",
        "signing_secret_encrypted",
        "timezone",
        "next_run_at",
        "last_run_at",
        "trigger_source",
        "total_assets",
        "success_assets",
        "failed_assets",
        "error_summary",
        "last_enqueued_at",
        "heartbeat_at",
        "lease_token",
    }
    for table_name, columns in CENTER_CURRENT_TABLES.items()
}

CLOUD_CURRENT_TABLES = {
    "cloud_admin_users": frozenset({"id", "username", "password_hash", "is_active", "created_at"}),
    "cloud_audit_logs": frozenset({"audit_id", "event_type", "payload", "created_at"}),
    "cloud_auth_sessions": frozenset({"token_hash", "user_id", "expires_at", "created_at"}),
    "customers": frozenset({"customer_id", "name", "created_at"}),
    "installation_heartbeats": frozenset({"heartbeat_id", "installation_id", "asset_count", "center_version", "enabled_features", "created_at"}),
    "installations": frozenset({"installation_id", "license_id", "customer_id", "partner_id", "machine_fingerprint_hash", "center_version", "asset_count", "enabled_features", "first_activated_at", "last_heartbeat_at", "heartbeat_status", "license_status"}),
    "licenses": frozenset({"license_id", "customer_id", "partner_id", "license_key_hash", "max_assets", "enabled_features", "allowed_modes", "status", "issued_at", "expires_at", "grace_period_days"}),
    "package_signatures": frozenset({"package_id", "package_type", "version", "signature", "created_at"}),
    "partners": frozenset({"partner_id", "name", "created_at"}),
}

CURRENT_BASELINE_CONTRACTS = {
    "center": SchemaContract(
        revision=CENTER_CURRENT_BASELINE_REVISION,
        tables=CENTER_CURRENT_TABLES,
        indexes={
            "collection_runs": frozenset({"uq_collection_runs_one_active_per_job"}),
            "notification_outbox_deliveries": frozenset({"ix_notification_outbox_deliveries_status_updated"}),
        },
    ),
    "cloud": SchemaContract(revision=CLOUD_CURRENT_BASELINE_REVISION, tables=CLOUD_CURRENT_TABLES, indexes={}),
}

LEGACY_FLOOR_CONTRACTS = {
    "center": SchemaContract(revision=CENTER_LEGACY_FLOOR_REVISION, tables=CENTER_LEGACY_TABLES, indexes={}),
}
