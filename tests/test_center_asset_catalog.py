from __future__ import annotations

from center.backend.app.db.session import create_sqlite_memory_session_factory, initialize_database
from center.backend.app.services.asset_catalog import AssetPlatformRepository


def test_asset_platform_catalog_contains_common_operations_assets() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    with session_factory() as session:
        items = {item.platform_id: item for item in AssetPlatformRepository(session).list()}

    assert len(items) == 23
    assert items["windows_server"].default_port == 5986
    assert items["mysql"].name == "MySQL/MariaDB"
    assert items["mysql"].category == "database"
    assert items["mysql"].protocols == ["MySQL"]
    assert items["mysql"].default_port == 3306
    assert items["network_device"].protocols == ["SNMP"]
    assert items["network_device"].default_port == 161
    assert items["firewall"].protocols == ["SNMP", "SSH"]
    assert items["windows_server"].capability_level == "managed"
    assert items["nginx"].capability_level == "execution"
    assert items["routeros"].protocols == ["SSH", "ROUTEROS_API_TLS"]
    assert items["routeros"].capability_level == "execution"
