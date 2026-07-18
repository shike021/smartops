from __future__ import annotations

import argparse
import os
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import MetaData, create_engine, inspect


ROOT = Path(__file__).resolve().parents[1]
VERSION_TABLES = {"center": "center_alembic_version", "cloud": "cloud_alembic_version"}


class LegacySchemaError(RuntimeError):
    pass


def _metadata_for(component: str) -> MetaData:
    if component == "center":
        from center.backend.app.models import Base
    elif component == "cloud":
        from cloud.backend.app.models import Base
    else:
        raise ValueError(f"unknown migration component: {component}")
    return Base.metadata


def _config_for(component: str, database_url: str) -> Config:
    config = Config(str(ROOT / component / "backend" / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / component / "backend" / "alembic"))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


def _is_current_schema(component: str, database_url: str) -> bool:
    metadata = _metadata_for(component)
    inspector = inspect(create_engine(database_url, future=True))
    existing_tables = set(inspector.get_table_names())
    missing_tables = sorted(set(metadata.tables) - existing_tables)
    missing_columns = {
        table_name: sorted({column.name for column in table.columns} - {column["name"] for column in inspector.get_columns(table_name)})
        for table_name, table in metadata.tables.items()
        if table_name in existing_tables
    }
    missing_columns = {table_name: columns for table_name, columns in missing_columns.items() if columns}
    missing_indexes = {
        table_name: sorted(
            {index.name for index in table.indexes if index.name}
            - {index["name"] for index in inspector.get_indexes(table_name)}
        )
        for table_name, table in metadata.tables.items()
        if table_name in existing_tables
    }
    missing_indexes = {table_name: indexes for table_name, indexes in missing_indexes.items() if indexes}
    if missing_tables or missing_columns or missing_indexes:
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
        raise LegacySchemaError(
            f"refusing to stamp unversioned {component} database because it does not match the baseline: {'; '.join(details)}"
        )
    return True


def upgrade_database(component: str, database_url: str) -> None:
    config = _config_for(component, database_url)
    inspector = inspect(create_engine(database_url, future=True))
    version_table = VERSION_TABLES[component]
    tables = set(inspector.get_table_names())
    if version_table in tables:
        command.upgrade(config, "head")
        return
    component_tables = set(_metadata_for(component).tables)
    if not (tables & component_tables):
        command.upgrade(config, "head")
        return

    _is_current_schema(component, database_url)
    command.stamp(config, ScriptDirectory.from_config(config).get_base())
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
