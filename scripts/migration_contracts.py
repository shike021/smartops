from __future__ import annotations

from dataclasses import dataclass
import re
from types import MappingProxyType
from typing import Mapping

import sqlalchemy as sa
from sqlalchemy import Inspector


@dataclass(frozen=True)
class ColumnSignature:
    name: str
    type_name: str
    nullable: bool


@dataclass(frozen=True)
class ForeignKeySignature:
    columns: tuple[str, ...]
    referred_table: str
    referred_columns: tuple[str, ...]


@dataclass(frozen=True)
class UniqueSignature:
    name: str | None
    columns: tuple[str, ...]


@dataclass(frozen=True)
class IndexSignature:
    name: str
    columns: tuple[str, ...]
    unique: bool
    predicate: str | None = None


@dataclass(frozen=True)
class TableSignature:
    columns: tuple[ColumnSignature, ...]
    primary_key: tuple[str, ...]
    foreign_keys: tuple[ForeignKeySignature, ...] = ()
    unique_constraints: tuple[UniqueSignature, ...] = ()
    indexes: tuple[IndexSignature, ...] = ()

    @property
    def column_names(self) -> frozenset[str]:
        return frozenset(column.name for column in self.columns)


@dataclass(frozen=True)
class SchemaContract:
    revision: str
    tables: Mapping[str, TableSignature]

    def mismatch_details(self, inspector: Inspector) -> list[str]:
        dialect_name = inspector.bind.dialect.name
        existing_tables = set(inspector.get_table_names())
        missing_tables = sorted(set(self.tables) - existing_tables)
        missing_columns: list[str] = []
        incompatible_types: list[str] = []
        incompatible_nullability: list[str] = []
        incompatible_primary_keys: list[str] = []
        incompatible_foreign_keys: list[str] = []
        incompatible_uniques: list[str] = []
        missing_indexes: list[str] = []
        incompatible_indexes: list[str] = []

        for table_name, expected in self.tables.items():
            if table_name not in existing_tables:
                continue
            actual_columns = {column["name"]: column for column in inspector.get_columns(table_name)}
            missing_columns.extend(
                f"{table_name}.{column.name}" for column in expected.columns if column.name not in actual_columns
            )
            for column in expected.columns:
                actual = actual_columns.get(column.name)
                if actual is None:
                    continue
                actual_type = _type_signature(actual["type"], dialect_name=dialect_name)
                expected_type = _expected_type_signature(column.type_name, dialect_name=dialect_name)
                if actual_type != expected_type:
                    incompatible_types.append(f"{table_name}.{column.name}")
                if bool(actual["nullable"]) != column.nullable:
                    incompatible_nullability.append(f"{table_name}.{column.name}")

            actual_primary_key = tuple(inspector.get_pk_constraint(table_name).get("constrained_columns") or ())
            if actual_primary_key != expected.primary_key:
                incompatible_primary_keys.append(table_name)

            expected_foreign_keys = set(expected.foreign_keys)
            actual_foreign_keys = {
                ForeignKeySignature(
                    tuple(foreign_key.get("constrained_columns") or ()),
                    str(foreign_key.get("referred_table")),
                    tuple(foreign_key.get("referred_columns") or ()),
                )
                for foreign_key in inspector.get_foreign_keys(table_name)
                if set(foreign_key.get("constrained_columns") or ()) <= expected.column_names
            }
            if actual_foreign_keys != expected_foreign_keys:
                incompatible_foreign_keys.append(table_name)

            expected_uniques = set(expected.unique_constraints)
            actual_uniques = set()
            for unique in inspector.get_unique_constraints(table_name):
                columns = tuple(unique.get("column_names") or ())
                if not set(columns) <= expected.column_names:
                    continue
                matching_expected = next(
                    (signature for signature in expected.unique_constraints if signature.columns == columns),
                    None,
                )
                name = unique.get("name") if matching_expected and matching_expected.name is not None else None
                actual_uniques.add(UniqueSignature(name, columns))
            if actual_uniques != expected_uniques:
                incompatible_uniques.append(table_name)

            actual_indexes = {
                _index_signature(index)
                for index in inspector.get_indexes(table_name)
                if not index.get("duplicates_constraint")
                and set(index.get("column_names") or ()) <= expected.column_names
            }
            expected_index_names = {index.name for index in expected.indexes}
            actual_index_names = {index.name for index in actual_indexes}
            if expected_index_names - actual_index_names:
                missing_indexes.append(table_name)
            elif actual_indexes != set(expected.indexes):
                incompatible_indexes.append(table_name)

        details = []
        if missing_tables:
            details.append(f"missing tables: {', '.join(missing_tables)}")
        if missing_columns:
            details.append(f"missing columns: {', '.join(sorted(missing_columns))}")
        if incompatible_types:
            details.append(f"incompatible column types: {', '.join(sorted(incompatible_types))}")
        if incompatible_nullability:
            details.append(f"incompatible nullability: {', '.join(sorted(incompatible_nullability))}")
        if incompatible_primary_keys:
            details.append(f"incompatible primary keys: {', '.join(sorted(incompatible_primary_keys))}")
        if incompatible_foreign_keys:
            details.append(f"incompatible foreign keys: {', '.join(sorted(incompatible_foreign_keys))}")
        if incompatible_uniques:
            details.append(f"incompatible unique constraints: {', '.join(sorted(incompatible_uniques))}")
        if missing_indexes:
            details.append(f"missing indexes: {', '.join(sorted(missing_indexes))}")
        if incompatible_indexes:
            details.append(f"incompatible indexes: {', '.join(sorted(incompatible_indexes))}")
        return details


def _type_signature(
    column_type: sa.types.TypeEngine[object], *, dialect_name: str | None = None
) -> str:
    if isinstance(column_type, sa.Text):
        return "text"
    if isinstance(column_type, sa.String):
        return f"varchar:{column_type.length}"
    if isinstance(column_type, sa.Integer):
        return "integer"
    if isinstance(column_type, sa.Boolean):
        return "boolean"
    if isinstance(column_type, sa.DateTime):
        if dialect_name == "sqlite":
            return "datetime"
        return "datetime:timezone" if column_type.timezone else "datetime:naive"
    if isinstance(column_type, sa.JSON):
        return "json"
    return type(column_type).__name__.lower()


def _expected_type_signature(type_name: str, *, dialect_name: str) -> str:
    if dialect_name == "sqlite" and type_name.startswith("datetime:"):
        return "datetime"
    return type_name


_STATUS_COLUMN = r'(?:[a-z_][a-z0-9_]*\.)?"?status"?'
_SQL_STRING_ITEM = re.compile(
    r"^\s*\(?\s*'(?P<value>(?:''|[^'])*)'\s*"
    r"(?:::\s*(?:character varying|varchar|text))?\s*\)?\s*"
    r"(?:::\s*text)?\s*$"
)
_STATUS_IN = re.compile(rf"^\s*{_STATUS_COLUMN}\s+in\s*\((?P<values>.*)\)\s*$")
_STATUS_ANY = re.compile(
    rf"^\s*\(?\s*{_STATUS_COLUMN}\s*\)?\s*"
    r"(?:::\s*(?:character varying|varchar|text))?\s*=\s*any\s*"
    r"\(\s*\(?\s*array\[(?P<values>.*?)\]\s*\)?\s*"
    r"(?:::\s*(?:character varying|varchar|text)\[\])?\s*\)\s*$"
)


def _status_membership_signature(predicate: str) -> str | None:
    predicate = _strip_outer_parentheses(predicate)
    match = _STATUS_IN.fullmatch(predicate) or _STATUS_ANY.fullmatch(predicate)
    if match is None:
        return None
    values = []
    for item in match.group("values").split(","):
        value_match = _SQL_STRING_ITEM.fullmatch(item)
        if value_match is None:
            return None
        values.append(value_match.group("value").replace("''", "'"))
    if not values:
        return None
    return f"status:in:{','.join(sorted(values))}"


def _strip_outer_parentheses(value: str) -> str:
    while value.startswith("(") and value.endswith(")"):
        depth = 0
        in_string = False
        wraps_expression = True
        index = 0
        while index < len(value):
            character = value[index]
            if character == "'":
                if in_string and index + 1 < len(value) and value[index + 1] == "'":
                    index += 2
                    continue
                in_string = not in_string
            elif not in_string:
                if character == "(":
                    depth += 1
                elif character == ")":
                    depth -= 1
                    if depth == 0 and index != len(value) - 1:
                        wraps_expression = False
                        break
            index += 1
        if not wraps_expression or depth != 0 or in_string:
            break
        value = value[1:-1].strip()
    return value


def _predicate_signature(index: dict[str, object]) -> str | None:
    dialect_options = index.get("dialect_options") or {}
    where = next((value for key, value in dialect_options.items() if key.endswith("_where")), None)
    if where is None:
        return None
    normalized = " ".join(str(where).lower().split())
    return _status_membership_signature(normalized) or normalized


def _index_signature(index: dict[str, object]) -> IndexSignature:
    return IndexSignature(
        name=str(index["name"]),
        columns=tuple(index.get("column_names") or ()),
        unique=bool(index.get("unique")),
        predicate=_predicate_signature(index),
    )


def _table(
    columns: tuple[tuple[str, str, bool], ...],
    primary_key: tuple[str, ...],
    *,
    foreign_keys: tuple[tuple[tuple[str, ...], str, tuple[str, ...]], ...] = (),
    unique_constraints: tuple[tuple[str | None, tuple[str, ...]], ...] = (),
    indexes: tuple[tuple[str, tuple[str, ...], bool, str | None], ...] = (),
) -> TableSignature:
    return TableSignature(
        columns=tuple(ColumnSignature(*column) for column in columns),
        primary_key=primary_key,
        foreign_keys=tuple(ForeignKeySignature(*foreign_key) for foreign_key in foreign_keys),
        unique_constraints=tuple(UniqueSignature(*unique) for unique in unique_constraints),
        indexes=tuple(IndexSignature(*index) for index in indexes),
    )


CENTER_LEGACY_FLOOR_REVISION = "7a38b0044507"
CENTER_CURRENT_BASELINE_REVISION = "54e9a15b0d3a"
CLOUD_CURRENT_BASELINE_REVISION = "ceb23b0084cb"


CENTER_CURRENT_TABLES = MappingProxyType(
    {
        "action_runs": _table(
            (("action_run_id", "varchar:64", False), ("approval_request_id", "varchar:64", False), ("status", "varchar:32", False), ("stdout", "text", True), ("stderr", "text", True), ("exit_code", "integer", True), ("verification_result", "json", False)),
            ("action_run_id",),
        ),
        "ai_analysis_records": _table(
            (("analysis_id", "varchar:64", False), ("incident_id", "varchar:64", False), ("data_policy", "varchar:64", False), ("request_audit", "json", False), ("response_payload", "json", False), ("created_at", "datetime:naive", False)),
            ("analysis_id",),
            foreign_keys=((('incident_id',), "incidents", ('incident_id',)),),
        ),
        "approval_requests": _table(
            (("approval_request_id", "varchar:64", False), ("incident_id", "varchar:64", False), ("playbook_id", "varchar:128", False), ("risk_level", "varchar:16", False), ("status", "varchar:32", False), ("channel_id", "varchar:128", False), ("approval_group", "varchar:128", False), ("params", "json", False)),
            ("approval_request_id",),
        ),
        "assets": _table(
            (("asset_id", "varchar:64", False), ("hostname", "varchar:255", False), ("ip", "varchar:64", False), ("ssh_port", "integer", False), ("asset_type", "varchar:64", False), ("os_type", "varchar:64", False), ("credential_id", "varchar:64", True), ("tags", "json", False), ("health_status", "varchar:32", False), ("created_at", "datetime:naive", False)),
            ("asset_id",),
            foreign_keys=((('credential_id',), "credentials", ('credential_id',)),),
        ),
        "auth_sessions": _table(
            (("token_hash", "varchar:64", False), ("user_id", "integer", False), ("expires_at", "datetime:naive", False), ("created_at", "datetime:naive", False)),
            ("token_hash",),
            foreign_keys=((('user_id',), "users", ('id',)),),
        ),
        "collection_jobs": _table(
            (("job_id", "varchar:64", False), ("name", "varchar:255", False), ("asset_ids", "json", False), ("template_id", "varchar:128", False), ("schedule", "varchar:128", False), ("timezone", "varchar:64", False), ("next_run_at", "datetime:timezone", True), ("last_run_at", "datetime:timezone", True), ("enabled", "boolean", False), ("created_at", "datetime:naive", False)),
            ("job_id",),
        ),
        "collection_runs": _table(
            (("run_id", "varchar:64", False), ("job_id", "varchar:64", False), ("status", "varchar:32", False), ("trigger_source", "varchar:32", False), ("total_assets", "integer", False), ("success_assets", "integer", False), ("failed_assets", "integer", False), ("error_summary", "text", True), ("last_enqueued_at", "datetime:timezone", True), ("heartbeat_at", "datetime:timezone", True), ("lease_token", "varchar:64", True), ("started_at", "datetime:naive", True), ("ended_at", "datetime:naive", True)),
            ("run_id",),
            indexes=(("uq_collection_runs_one_active_per_job", ("job_id",), True, "status:in:queued,running"),),
        ),
        "credentials": _table(
            (("credential_id", "varchar:64", False), ("name", "varchar:255", False), ("username", "varchar:255", False), ("auth_type", "varchar:32", False), ("encrypted_secret", "text", False)),
            ("credential_id",),
        ),
        "im_channels": _table(
            (("channel_id", "varchar:64", False), ("channel_type", "varchar:32", False), ("webhook_url_encrypted", "text", False), ("signing_secret_encrypted", "text", True), ("enabled", "boolean", False)),
            ("channel_id",),
        ),
        "incidents": _table(
            (("incident_id", "varchar:64", False), ("title", "varchar:255", False), ("severity", "varchar:32", False), ("status", "varchar:32", False), ("asset_ids", "json", False), ("evidence", "json", False)),
            ("incident_id",),
        ),
        "license_status": _table(
            (("installation_id", "varchar:64", False), ("license_id", "varchar:64", False), ("status", "varchar:32", False), ("last_heartbeat_at", "datetime:naive", True), ("token_payload", "json", False), ("encrypted_license_token", "text", True)),
            ("installation_id",),
        ),
        "log_events": _table(
            (("event_id", "varchar:64", False), ("asset_id", "varchar:64", False), ("source_type", "varchar:64", False), ("timestamp", "datetime:naive", False), ("severity", "varchar:32", False), ("message", "text", False), ("fingerprint", "varchar:128", False), ("raw_block_path", "varchar:512", True)),
            ("event_id",),
            foreign_keys=((('asset_id',), "assets", ('asset_id',)),),
        ),
        "notification_outbox_deliveries": _table(
            (("delivery_id", "varchar:64", False), ("event_id", "varchar:64", False), ("channel_id", "varchar:64", False), ("status", "varchar:32", False), ("attempts", "integer", False), ("last_error_type", "varchar:128", True), ("created_at", "datetime:timezone", False), ("updated_at", "datetime:timezone", False), ("claimed_at", "datetime:timezone", True), ("delivered_at", "datetime:timezone", True)),
            ("delivery_id",),
            foreign_keys=((('channel_id',), "im_channels", ('channel_id',)), (('event_id',), "notification_outbox_events", ('event_id',))),
            unique_constraints=(("uq_notification_outbox_delivery_event_channel", ("event_id", "channel_id")),),
            indexes=(("ix_notification_outbox_deliveries_status_updated", ("status", "updated_at"), False, None),),
        ),
        "notification_outbox_events": _table(
            (("event_id", "varchar:64", False), ("incident_id", "varchar:64", False), ("source_run_id", "varchar:64", False), ("event_kind", "varchar:32", False), ("severity", "varchar:32", False), ("created_at", "datetime:timezone", False)),
            ("event_id",),
            foreign_keys=((('incident_id',), "incidents", ('incident_id',)), (('source_run_id',), "collection_runs", ('run_id',))),
            unique_constraints=(("uq_notification_outbox_event_identity", ("incident_id", "source_run_id", "event_kind", "severity")),),
        ),
        "roles": _table(
            (("id", "integer", False), ("name", "varchar:128", False), ("permissions", "json", False)),
            ("id",),
            unique_constraints=((None, ("name",)),),
        ),
        "system_audit_logs": _table(
            (("audit_id", "integer", False), ("event_type", "varchar:128", False), ("payload", "json", False), ("created_at", "datetime:naive", False)),
            ("audit_id",),
        ),
        "users": _table(
            (("id", "integer", False), ("username", "varchar:128", False), ("password_hash", "varchar:255", False), ("role", "varchar:32", False), ("is_active", "boolean", False), ("created_at", "datetime:naive", False)),
            ("id",),
            unique_constraints=((None, ("username",)),),
        ),
        "weekly_reports": _table(
            (("report_id", "varchar:64", False), ("week_start", "datetime:naive", False), ("health_score", "integer", False), ("content_markdown", "text", False)),
            ("report_id",),
        ),
    }
)


_LEGACY_REMOVED_COLUMNS = MappingProxyType(
    {
        "action_runs": frozenset({"verification_result"}),
        "approval_requests": frozenset({"params"}),
        "assets": frozenset({"credential_id", "ssh_port"}),
        "collection_jobs": frozenset({"timezone", "next_run_at", "last_run_at"}),
        "collection_runs": frozenset({"trigger_source", "total_assets", "success_assets", "failed_assets", "error_summary", "last_enqueued_at", "heartbeat_at", "lease_token"}),
        "im_channels": frozenset({"signing_secret_encrypted"}),
        "license_status": frozenset({"encrypted_license_token"}),
        "users": frozenset({"role"}),
    }
)


def _legacy_table(table_name: str, current: TableSignature) -> TableSignature:
    removed = _LEGACY_REMOVED_COLUMNS.get(table_name, frozenset())
    return TableSignature(
        columns=tuple(column for column in current.columns if column.name not in removed),
        primary_key=current.primary_key,
        foreign_keys=tuple(
            foreign_key for foreign_key in current.foreign_keys if not (set(foreign_key.columns) & removed)
        ),
        unique_constraints=current.unique_constraints,
        indexes=current.indexes,
    )


CENTER_LEGACY_TABLES = MappingProxyType(
    {table_name: _legacy_table(table_name, table) for table_name, table in CENTER_CURRENT_TABLES.items()}
)

CLOUD_CURRENT_TABLES = MappingProxyType(
    {
        "cloud_admin_users": _table(
            (("id", "integer", False), ("username", "varchar:128", False), ("password_hash", "varchar:255", False), ("is_active", "boolean", False), ("created_at", "datetime:naive", False)),
            ("id",),
            unique_constraints=((None, ("username",)),),
        ),
        "cloud_audit_logs": _table(
            (("audit_id", "integer", False), ("event_type", "varchar:128", False), ("payload", "json", False), ("created_at", "datetime:naive", False)),
            ("audit_id",),
        ),
        "cloud_auth_sessions": _table(
            (("token_hash", "varchar:64", False), ("user_id", "integer", False), ("expires_at", "datetime:naive", False), ("created_at", "datetime:naive", False)),
            ("token_hash",),
            foreign_keys=((('user_id',), "cloud_admin_users", ('id',)),),
        ),
        "customers": _table(
            (("customer_id", "varchar:64", False), ("name", "varchar:255", False), ("created_at", "datetime:naive", False)),
            ("customer_id",),
        ),
        "installation_heartbeats": _table(
            (("heartbeat_id", "integer", False), ("installation_id", "varchar:64", False), ("asset_count", "integer", False), ("center_version", "varchar:64", False), ("enabled_features", "json", False), ("created_at", "datetime:naive", False)),
            ("heartbeat_id",),
        ),
        "installations": _table(
            (("installation_id", "varchar:64", False), ("license_id", "varchar:64", False), ("customer_id", "varchar:64", False), ("partner_id", "varchar:64", False), ("machine_fingerprint_hash", "varchar:128", False), ("center_version", "varchar:64", False), ("asset_count", "integer", False), ("enabled_features", "json", False), ("first_activated_at", "datetime:naive", False), ("last_heartbeat_at", "datetime:naive", True), ("heartbeat_status", "varchar:32", False), ("license_status", "varchar:32", False)),
            ("installation_id",),
        ),
        "licenses": _table(
            (("license_id", "varchar:64", False), ("customer_id", "varchar:64", False), ("partner_id", "varchar:64", False), ("license_key_hash", "varchar:128", False), ("max_assets", "integer", False), ("enabled_features", "json", False), ("allowed_modes", "json", False), ("status", "varchar:32", False), ("issued_at", "datetime:naive", False), ("expires_at", "datetime:naive", False), ("grace_period_days", "integer", False)),
            ("license_id",),
        ),
        "package_signatures": _table(
            (("package_id", "varchar:64", False), ("package_type", "varchar:64", False), ("version", "varchar:64", False), ("signature", "varchar:255", False), ("created_at", "datetime:naive", False)),
            ("package_id",),
        ),
        "partners": _table(
            (("partner_id", "varchar:64", False), ("name", "varchar:255", False), ("created_at", "datetime:naive", False)),
            ("partner_id",),
        ),
    }
)

CURRENT_BASELINE_CONTRACTS = MappingProxyType(
    {
        "center": SchemaContract(CENTER_CURRENT_BASELINE_REVISION, CENTER_CURRENT_TABLES),
        "cloud": SchemaContract(CLOUD_CURRENT_BASELINE_REVISION, CLOUD_CURRENT_TABLES),
    }
)

LEGACY_FLOOR_CONTRACTS = MappingProxyType(
    {"center": SchemaContract(CENTER_LEGACY_FLOOR_REVISION, CENTER_LEGACY_TABLES)}
)
