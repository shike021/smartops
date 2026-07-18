from __future__ import annotations

import argparse
import os
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

from scripts.migration_contracts import CURRENT_BASELINE_CONTRACTS, LEGACY_FLOOR_CONTRACTS


ROOT = Path(__file__).resolve().parents[1]
VERSION_TABLES = {"center": "center_alembic_version", "cloud": "cloud_alembic_version"}


class LegacySchemaError(RuntimeError):
    pass


def _config_for(component: str, database_url: str) -> Config:
    config = Config(str(ROOT / component / "backend" / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / component / "backend" / "alembic"))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


def _stamp_revision_for(component: str, database_url: str) -> str:
    inspector = inspect(create_engine(database_url, future=True))
    current_contract = CURRENT_BASELINE_CONTRACTS[component]
    details = current_contract.mismatch_details(inspector)
    if not details:
        return current_contract.revision

    legacy_contract = LEGACY_FLOOR_CONTRACTS.get(component)
    if legacy_contract and not legacy_contract.mismatch_details(inspector):
        has_legacy_only_columns = any(
            expected_table.column_names - {column["name"] for column in inspector.get_columns(table_name)}
            for table_name, expected_table in current_contract.tables.items()
        )
        if has_legacy_only_columns:
            return legacy_contract.revision

    if legacy_contract and details == ["incompatible nullability: action_runs.verification_result"]:
        return legacy_contract.revision

    raise LegacySchemaError(
        f"refusing to stamp unversioned {component} database because it does not match a known baseline: {'; '.join(details)}"
    )


def upgrade_database(component: str, database_url: str) -> None:
    config = _config_for(component, database_url)
    inspector = inspect(create_engine(database_url, future=True))
    version_table = VERSION_TABLES[component]
    tables = set(inspector.get_table_names())
    if version_table in tables:
        command.upgrade(config, "head")
        return
    component_tables = set(CURRENT_BASELINE_CONTRACTS[component].tables)
    if not (tables & component_tables):
        command.upgrade(config, "head")
        return

    command.stamp(config, _stamp_revision_for(component, database_url))
    command.upgrade(config, "head")


def main() -> None:
    parser = argparse.ArgumentParser(description="Upgrade one SmartOps database through Alembic.")
    parser.add_argument("component", choices=sorted(VERSION_TABLES))
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    args = parser.parse_args()
    if not args.database_url:
        parser.error("DATABASE_URL or --database-url is required")
    upgrade_database(args.component, args.database_url)


if __name__ == "__main__":
    main()
