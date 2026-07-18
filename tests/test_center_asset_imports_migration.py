from __future__ import annotations

from importlib import import_module
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect


ROOT = Path(__file__).resolve().parents[1]


def test_asset_import_revision_follows_task3_and_creates_safe_preview_table(tmp_path: Path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'center-asset-imports.db'}"
    config = Config(str(ROOT / "center/backend/alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "center/backend/alembic"))
    config.set_main_option("sqlalchemy.url", database_url)

    command.upgrade(config, "c8e6f1a4d903")
    assert "asset_imports" not in inspect(create_engine(database_url)).get_table_names()
    command.upgrade(config, "e1f4d2c9b705")

    revision = import_module("center.backend.alembic.versions.e1f4d2c9b705_add_asset_import_previews")
    columns = {column["name"] for column in inspect(create_engine(database_url)).get_columns("asset_imports")}
    assert revision.down_revision == "c8e6f1a4d903"
    assert columns == {
        "import_id", "mode", "rows", "summary", "file_sha256", "status", "creator_username",
        "created_at", "expires_at", "committed_at", "committed_asset_ids",
    }
    assert not {"raw_file", "file_content", "secret"} & columns
