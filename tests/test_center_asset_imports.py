from __future__ import annotations

import csv
import io
import json
import zipfile
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from threading import Barrier
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session, sessionmaker

from aiops_common.license import LicenseClaims
from center.backend.app.db.session import create_sqlite_memory_session_factory, get_session, initialize_database
from center.backend.app.main import app
from center.backend.app.models import Asset, AssetImport, AssetPlatform, SystemAuditLog
from center.backend.app.services.asset_imports import AssetImportError, AssetImportRepository
from center.backend.app.state import state


HEADERS = ["资产ID", "名称", "地址", "端口", "平台", "节点路径", "操作系统", "标签", "已有凭据ID"]


@pytest.fixture
def import_client() -> Iterator[tuple[TestClient, object]]:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    previous_claims, previous_heartbeat = state.license_claims, state.last_heartbeat_at
    now = datetime.now(timezone.utc)
    state.license_claims = LicenseClaims(
        license_id="lic_imports",
        customer_id="customer_imports",
        partner_id="partner_imports",
        installation_id="inst_imports",
        max_assets=10,
        enabled_features=["collection"],
        allowed_modes=["playbook"],
        issued_at=now - timedelta(minutes=1),
        expires_at=now + timedelta(days=1),
        grace_period_days=7,
    )
    state.last_heartbeat_at = now
    app.dependency_overrides[get_session] = override_session
    try:
        yield TestClient(app), session_factory
    finally:
        app.dependency_overrides.clear()
        state.license_claims, state.last_heartbeat_at = previous_claims, previous_heartbeat


def _csv_bytes(rows: list[list[str]], headers: list[str] = HEADERS) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(headers)
    writer.writerows(rows)
    return ("\ufeff" + output.getvalue()).encode("utf-8")


def _xlsx_bytes(rows: list[list[str]], *, formula: bool = False, hidden_formula: bool = False) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "资产导入"
    sheet.append(HEADERS)
    for row in rows:
        sheet.append(row)
    if formula:
        sheet.cell(row=2, column=2, value="=NOW()")
    if hidden_formula:
        hidden = workbook.create_sheet("隐藏内容")
        hidden.sheet_state = "hidden"
        hidden.cell(row=1, column=1, value="=NOW()")
    output = io.BytesIO()
    workbook.save(output)
    return output.getvalue()


def _macro_xlsx_bytes(rows: list[list[str]]) -> bytes:
    source = io.BytesIO(_xlsx_bytes(rows))
    output = io.BytesIO()
    with zipfile.ZipFile(source) as input_archive, zipfile.ZipFile(output, "w") as output_archive:
        for item in input_archive.infolist():
            output_archive.writestr(item, input_archive.read(item.filename))
        output_archive.writestr("xl/vbaProject.bin", b"not-a-real-macro-but-must-never-be-accepted")
    return output.getvalue()


def _preview(client: TestClient, content: bytes, filename: str = "assets.csv", mode: str = "create") -> dict[str, object]:
    response = client.post(
        "/api/assets/imports/preview",
        data={"mode": mode},
        files={"file": (filename, content, "text/csv" if filename.endswith("csv") else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_import_templates_are_chinese_safe_and_parseable(import_client) -> None:
    client, _ = import_client

    csv_response = client.get("/api/assets/import-template?format=csv")
    xlsx_response = client.get("/api/assets/import-template?format=xlsx")

    assert csv_response.status_code == 200
    assert csv_response.headers["content-type"].startswith("text/csv")
    csv_rows = list(csv.reader(io.StringIO(csv_response.content.decode("utf-8-sig"))))
    assert csv_rows[0] == HEADERS
    assert csv_rows[1][0] == ""
    assert all("密码" not in value and "token" not in value.lower() for value in csv_rows[0] + csv_rows[1])
    assert xlsx_response.status_code == 200
    workbook = load_workbook(io.BytesIO(xlsx_response.content), read_only=True, data_only=False)
    try:
        assert list(workbook.active.values)[:2] == [tuple(HEADERS), (None, "示例 Linux 主机", "192.0.2.10", 22, "host_linux", "默认组织", "linux", "示例", None)]
    finally:
        workbook.close()


def test_import_routes_publish_typed_safe_response_schemas(import_client) -> None:
    client, _ = import_client

    schema = client.get("/openapi.json").json()

    assert {"AssetImportResponse", "AssetImportCommitResponse", "AssetImportRowResponse", "AssetImportSummaryResponse"}.issubset(schema["components"]["schemas"])
    preview_schema = schema["paths"]["/api/assets/imports/preview"]["post"]["responses"]["201"]["content"]["application/json"]["schema"]
    assert preview_schema["$ref"].endswith("/AssetImportResponse")


def test_preview_accepts_bom_csv_and_xlsx_and_persists_sanitized_rows(import_client) -> None:
    client, session_factory = import_client
    csv_preview = _preview(client, _csv_bytes([["", "web-1", "192.0.2.21", "22", "host_linux", "默认组织", "linux", "生产,web", ""]]))
    xlsx_preview = _preview(client, _xlsx_bytes([["", "web-2", "192.0.2.22", "22", "host_linux", "默认组织", "linux", "", ""]]), "assets.xlsx")

    assert csv_preview["summary"] == {"total": 1, "valid": 1, "invalid": 0, "create": 1, "update": 0}
    assert xlsx_preview["rows"][0]["status"] == "valid"
    with session_factory() as session:
        record = session.get(AssetImport, csv_preview["import_id"])
        assert record is not None
        assert record.status == "previewed"
        assert record.file_sha256
        assert record.expires_at - record.created_at <= timedelta(minutes=30, seconds=1)
        stored = json.dumps(record.rows)
        assert "password" not in stored.lower()
        assert "raw" not in stored.lower()


@pytest.mark.parametrize(
    ("headers", "row", "filename"),
    [
        (HEADERS + ["密码"], ["", "web", "192.0.2.23", "22", "host_linux", "默认组织", "linux", "", "", "secret"], "secrets.csv"),
        (HEADERS, ["", "=HYPERLINK(\"https://bad\")", "192.0.2.24", "22", "host_linux", "默认组织", "linux", "", ""], "formula.csv"),
        ([*HEADERS, "名称"], ["", "web", "192.0.2.25", "22", "host_linux", "默认组织", "linux", "", "", "duplicate"], "duplicate-header.csv"),
        ([*HEADERS[:-1], "备注"], ["", "web", "192.0.2.25", "22", "host_linux", "默认组织", "linux", "", "note"], "unknown-header.csv"),
    ],
)
def test_preview_rejects_secrets_formula_like_cells_and_duplicate_headers(import_client, headers, row, filename) -> None:
    client, session_factory = import_client

    response = client.post("/api/assets/imports/preview", files={"file": (filename, _csv_bytes([row], headers), "text/csv")})

    assert response.status_code == 422
    with session_factory() as session:
        assert session.execute(text("SELECT COUNT(*) FROM asset_imports")).scalar_one() == 0
        assert "asset_import_preview_rejected" in list(session.scalars(select(SystemAuditLog.event_type)))


def test_preview_rejects_formula_macro_oversized_and_more_than_500_rows(import_client) -> None:
    client, _ = import_client
    formula = client.post("/api/assets/imports/preview", files={"file": ("formula.xlsx", _xlsx_bytes([["", "web", "192.0.2.26", "22", "host_linux", "默认组织", "linux", "", ""]], formula=True), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
    hidden_formula = client.post("/api/assets/imports/preview", files={"file": ("hidden-formula.xlsx", _xlsx_bytes([["", "web", "192.0.2.26", "22", "host_linux", "默认组织", "linux", "", ""]], hidden_formula=True), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
    macro = client.post("/api/assets/imports/preview", files={"file": ("macro.xlsx", _macro_xlsx_bytes([["", "web", "192.0.2.27", "22", "host_linux", "默认组织", "linux", "", ""]]), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
    too_many = client.post("/api/assets/imports/preview", files={"file": ("many.csv", _csv_bytes([["", f"web-{index}", f"192.0.2.{index % 250 + 1}", "22", "host_linux", "默认组织", "linux", "", ""] for index in range(501)]), "text/csv")})
    too_large = client.post("/api/assets/imports/preview", files={"file": ("large.csv", b"x" * (5 * 1024 * 1024 + 1), "text/csv")})
    unsupported = client.post("/api/assets/imports/preview", files={"file": ("assets.txt", _csv_bytes([["", "web", "192.0.2.28", "22", "host_linux", "默认组织", "linux", "", ""]]), "text/plain")})
    mismatched = client.post("/api/assets/imports/preview", files={"file": ("assets.xlsx", _csv_bytes([["", "web", "192.0.2.29", "22", "host_linux", "默认组织", "linux", "", ""]]), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})

    assert formula.status_code == 422
    assert hidden_formula.status_code == 422
    assert macro.status_code == 422
    assert too_many.status_code == 422
    assert too_large.status_code == 413
    assert unsupported.status_code == 422
    assert mismatched.status_code == 422


def test_preview_marks_invalid_rows_for_reference_duplicate_and_quota_errors(import_client) -> None:
    client, _ = import_client
    rows = [
        ["", "web-1", "192.0.2.31", "22", "missing", "默认组织", "linux", "", ""],
        ["", "web-1", "192.0.2.31", "22", "host_linux", "missing/path", "linux", "", "cred_missing"],
        ["", "web-1", "192.0.2.32", "22", "host_linux", "默认组织", "linux", "", ""],
    ]

    preview = _preview(client, _csv_bytes(rows))

    assert preview["summary"]["invalid"] == 3
    errors = " ".join(error for row in preview["rows"] for error in row["errors"])
    assert "资产平台不存在" in errors
    assert "资产节点不存在" in errors
    assert "凭据不存在或已停用" in errors
    assert "导入文件内存在重复资产" in errors
    assert "导入文件内存在重复资产" in preview["rows"][2]["errors"]


def test_update_rejects_another_assets_address_without_guessing_target(import_client) -> None:
    client, _ = import_client
    first = client.post("/api/assets", json={"hostname": "first", "ip": "192.0.2.33", "platform_id": "host_linux"}).json()
    client.post("/api/assets", json={"hostname": "second", "ip": "192.0.2.34", "platform_id": "host_linux"})

    preview = _preview(client, _csv_bytes([
        [first["asset_id"], "first", "192.0.2.34", "22", "host_linux", "默认组织", "linux", "", ""],
    ]), mode="update")

    assert preview["rows"][0]["status"] == "invalid"
    assert "资产名称或地址已存在" in preview["rows"][0]["errors"]


def test_update_rejects_duplicate_final_names_and_addresses_inside_file(import_client) -> None:
    client, _ = import_client
    first = client.post("/api/assets", json={"hostname": "first-target", "ip": "192.0.2.35", "platform_id": "host_linux"}).json()
    second = client.post("/api/assets", json={"hostname": "second-target", "ip": "192.0.2.36", "platform_id": "host_linux"}).json()

    preview = _preview(client, _csv_bytes([
        [first["asset_id"], "same-final", "192.0.2.37", "22", "host_linux", "默认组织", "linux", "", ""],
        [second["asset_id"], "same-final", "192.0.2.37", "22", "host_linux", "默认组织", "linux", "", ""],
    ]), mode="update")

    assert preview["rows"][1]["status"] == "invalid"
    assert "导入文件内存在重复资产" in preview["rows"][1]["errors"]


def test_preview_validates_address_port_disabled_platform_database_duplicate_and_quota(import_client) -> None:
    client, session_factory = import_client
    existing = client.post("/api/assets", json={"hostname": "existing", "ip": "192.0.2.60", "platform_id": "host_linux"})
    assert existing.status_code == 201
    with session_factory() as session:
        platform = session.get(AssetPlatform, "nginx")
        assert platform is not None
        platform.enabled = False
        session.commit()
    state.license_claims = replace(state.license_claims, max_assets=1)

    preview = _preview(client, _csv_bytes([
        ["", "bad-address", "not-an-ip", "70000", "nginx", "默认组织", "linux", "", ""],
        ["", "existing", "192.0.2.61", "22", "host_linux", "默认组织", "linux", "", ""],
        ["", "quota", "192.0.2.62", "22", "host_linux", "默认组织", "linux", "", ""],
    ]))

    errors = [row["errors"] for row in preview["rows"]]
    assert {"地址必须是有效 IP 地址", "端口必须在 1 到 65535 之间", "资产平台已停用"}.issubset(set(errors[0]))
    assert "资产名称或地址已存在" in errors[1]
    assert "许可证资产额度不足" in errors[2]


def test_update_requires_asset_id_and_commit_is_atomic_once_only_with_binding(import_client) -> None:
    client, session_factory = import_client
    credential = client.post("/api/credentials", json={"name": "ssh", "username": "ops", "auth_type": "password", "secret": {"password": "not-in-import"}})
    credential_id = credential.json()["credential_id"]
    created = client.post("/api/assets", json={"hostname": "old", "ip": "192.0.2.40", "platform_id": "host_linux"})
    asset_id = created.json()["asset_id"]
    missing_id = _preview(client, _csv_bytes([["", "updated", "192.0.2.41", "22", "host_linux", "默认组织", "linux", "", ""]]), mode="update")
    create_with_id = _preview(client, _csv_bytes([[asset_id, "copy", "192.0.2.42", "22", "host_linux", "默认组织", "linux", "", ""]]))
    update_unknown = _preview(client, _csv_bytes([["asset_missing", "updated", "192.0.2.43", "22", "host_linux", "默认组织", "linux", "", ""]]), mode="update")
    valid = _preview(client, _csv_bytes([[asset_id, "updated", "192.0.2.41", "22", "host_linux", "默认组织", "linux", "ops", credential_id]]), mode="update")

    assert missing_id["rows"][0]["status"] == "invalid"
    assert "新建导入不能填写资产ID" in create_with_id["rows"][0]["errors"]
    assert "资产ID不存在" in update_unknown["rows"][0]["errors"]
    committed = client.post(f"/api/assets/imports/{valid['import_id']}/commit")
    repeated = client.post(f"/api/assets/imports/{valid['import_id']}/commit")

    assert committed.status_code == 200, committed.text
    assert committed.json()["updated"] == 1
    assert repeated.status_code == 409
    with session_factory() as session:
        asset = session.get(Asset, asset_id)
        assert asset is not None and asset.hostname == "updated" and asset.credential_id == credential_id
        assert session.execute(text("SELECT status FROM asset_imports WHERE import_id = :import_id"), {"import_id": valid["import_id"]}).scalar_one() == "committed"


def test_commit_revalidates_expiry_and_rolls_back_all_rows(import_client) -> None:
    client, session_factory = import_client
    preview = _preview(client, _csv_bytes([
        ["", "new-1", "192.0.2.51", "22", "host_linux", "默认组织", "linux", "", ""],
        ["", "new-2", "192.0.2.52", "22", "host_linux", "默认组织", "linux", "", ""],
    ]))
    with session_factory() as session:
        session.get(Asset, "asset_000001")
        session.add(Asset(asset_id="asset_conflict", hostname="existing", ip="192.0.2.52", ssh_port=22, asset_type="host_linux", platform_id="host_linux", node_id="node_default", os_type="linux", tags=[]))
        session.commit()

    rejected = client.post(f"/api/assets/imports/{preview['import_id']}/commit")
    assert rejected.status_code == 409
    with session_factory() as session:
        assert session.scalar(select(Asset).where(Asset.ip == "192.0.2.51")) is None
        record = session.execute(text("SELECT status FROM asset_imports WHERE import_id = :import_id"), {"import_id": preview["import_id"]}).one()
        assert record.status == "failed"
        session.execute(text("UPDATE asset_imports SET expires_at = :expires_at WHERE import_id = :import_id"), {"expires_at": datetime.utcnow() - timedelta(seconds=1), "import_id": preview["import_id"]})
        session.commit()
    expired = client.post(f"/api/assets/imports/{preview['import_id']}/commit")
    assert expired.status_code == 409
    status = client.get(f"/api/assets/imports/{preview['import_id']}")
    assert status.status_code == 200
    assert status.json()["status"] == "failed"


def test_concurrent_commits_cannot_exceed_asset_quota(tmp_path) -> None:
    engine = create_engine(
        f"sqlite+pysqlite:///{tmp_path / 'asset-import-quota.db'}",
        connect_args={"check_same_thread": False},
        future=True,
    )
    session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)
    initialize_database(engine)
    previews: list[str] = []
    for index in range(2):
        with session_factory() as session:
            record = AssetImportRepository(session).preview(
                f"assets-{index}.csv",
                _csv_bytes([["", f"quota-{index}", f"192.0.2.{80 + index}", "22", "host_linux", "默认组织", "linux", "", ""]]),
                "create",
                max_assets=1,
            )
            previews.append(record.import_id)
    barrier = Barrier(2)

    def commit(import_id: str) -> str:
        with session_factory() as session:
            barrier.wait()
            try:
                return AssetImportRepository(session).commit(import_id, max_assets=1).status
            except AssetImportError:
                return "rejected"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [future.result() for future in [pool.submit(commit, import_id) for import_id in previews]]

    assert sorted(results) == ["committed", "rejected"]
    with session_factory() as session:
        assert session.scalar(select(text("COUNT(*)")).select_from(Asset)) == 1
        assert sorted(session.scalars(select(AssetImport.status))) == ["committed", "failed"]


def test_postgresql_quota_lock_uses_transaction_advisory_lock() -> None:
    from center.backend.app.services.asset_imports import _lock_asset_quota

    statements: list[str] = []

    class RecordingSession:
        def get_bind(self):
            return SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

        def execute(self, statement, parameters):
            statements.append(str(statement))
            assert parameters == {"lock_id": 7_243_691_337_246_801_921}

    _lock_asset_quota(RecordingSession())  # type: ignore[arg-type]

    assert statements == ["SELECT pg_advisory_xact_lock(:lock_id)"]


def test_preview_rejects_credentials_that_cannot_be_used_for_ssh(import_client) -> None:
    client, _ = import_client
    credential = client.post("/api/credentials", json={"name": "token", "username": "", "auth_type": "token", "secret": {"token": "not-in-import"}})
    credential_id = credential.json()["credential_id"]
    preview = _preview(client, _csv_bytes([
        ["", "new-binding-failure", "192.0.2.72", "22", "host_linux", "默认组织", "linux", "", credential_id],
    ]))

    assert preview["summary"]["valid"] == 0
    assert preview["rows"][0]["status"] == "invalid"
    assert "SSH 仅支持密码或私钥凭据" in preview["rows"][0]["errors"]


def test_preview_rejects_credential_for_platform_without_ssh_protocol(import_client) -> None:
    client, _ = import_client
    platform = client.post(
        "/api/asset-platforms",
        json={"platform_id": "inventory_import", "name": "仅导入纳管", "category": "host", "protocols": [], "capability_level": "inventory"},
    )
    assert platform.status_code == 201
    credential_id = client.post(
        "/api/credentials",
        json={"name": "ssh", "username": "ops", "auth_type": "password", "secret": {"password": "not-in-import"}},
    ).json()["credential_id"]

    preview = _preview(client, _csv_bytes([
        ["", "inventory-import", "192.0.2.73", "22", "inventory_import", "默认组织", "linux", "", credential_id],
    ]))

    assert preview["rows"][0]["status"] == "invalid"
    assert "资产平台不支持 SSH 协议" in preview["rows"][0]["errors"]
