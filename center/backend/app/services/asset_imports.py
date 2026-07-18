from __future__ import annotations

import csv
import hashlib
import io
import ipaddress
import re
from datetime import datetime, timedelta
from typing import Any, Literal
from uuid import uuid4

from openpyxl import Workbook, load_workbook
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from center.backend.app.models import Asset, AssetImport, AssetNode, AssetPlatform, Credential
from center.backend.app.services.audit import record_audit
from center.backend.app.services.asset_catalog import ensure_asset_catalog
from center.backend.app.services.credentials import AssetCredentialBindingRepository, CredentialServiceError, credential_supports_protocol


IMPORT_HEADERS = ["资产ID", "名称", "地址", "端口", "平台", "节点路径", "操作系统", "标签", "已有凭据ID"]
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_DATA_ROWS = 500
PREVIEW_TTL = timedelta(minutes=30)
SECRET_HEADER_PATTERN = re.compile(r"密码|私钥|令牌|口令|password|private[ _-]?key|token|api[ _-]?key|access[ _-]?key|secret", re.IGNORECASE)
FORMULA_PREFIXES = ("=", "+", "-", "@")


class AssetImportError(Exception):
    def __init__(self, detail: str, status_code: int = 422) -> None:
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code


class AssetImportRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def preview(
        self,
        filename: str | None,
        content: bytes,
        mode: Literal["create", "update"],
        creator_username: str | None = None,
        max_assets: int | None = None,
    ) -> AssetImport:
        try:
            raw_rows = parse_import_file(filename, content)
            rows = self._validate_rows(raw_rows, mode, max_assets=max_assets)
        except AssetImportError as exc:
            self._audit_and_commit("asset_import_preview_rejected", {"mode": mode, "reason": exc.detail})
            raise
        summary = summarize_rows(rows)
        now = datetime.utcnow()
        record = AssetImport(
            import_id=f"import_{uuid4().hex}",
            mode=mode,
            rows=rows,
            summary=summary,
            file_sha256=hashlib.sha256(content).hexdigest(),
            status="previewed",
            creator_username=creator_username,
            created_at=now,
            expires_at=now + PREVIEW_TTL,
            committed_asset_ids=[],
        )
        self.session.add(record)
        record_audit(self.session, "asset_import_previewed", {"import_id": record.import_id, "mode": mode, **summary})
        self.session.commit()
        self.session.refresh(record)
        return record

    def get(self, import_id: str) -> AssetImport:
        record = self.session.get(AssetImport, import_id)
        if record is None:
            raise AssetImportError("导入预检不存在", 404)
        if record.status == "previewed" and record.expires_at <= datetime.utcnow():
            record.status = "expired"
            record_audit(self.session, "asset_import_expired", {"import_id": import_id})
            self.session.commit()
        return record

    def commit(self, import_id: str, max_assets: int | None) -> AssetImport:
        record = self.get(import_id)
        if record.status == "expired":
            self._audit_and_commit("asset_import_commit_rejected", {"import_id": import_id, "reason": "expired"})
            raise AssetImportError("导入预检已过期", 409)
        if record.status != "previewed":
            self._audit_and_commit("asset_import_commit_rejected", {"import_id": import_id, "reason": "already_committed"})
            raise AssetImportError("导入预检已经提交", 409)
        ensure_asset_catalog(self.session)
        rows = record.rows
        claimed = None
        try:
            claimed = self.session.execute(
                update(AssetImport)
                .where(AssetImport.import_id == import_id, AssetImport.status == "previewed", AssetImport.expires_at > datetime.utcnow())
                .values(status="committing")
            )
            if claimed.rowcount != 1:
                self.session.rollback()
                self._audit_and_commit("asset_import_commit_rejected", {"import_id": import_id, "reason": "already_committed_or_expired"})
                raise AssetImportError("导入预检已经提交或已过期", 409)
            record.status = "committing"
            _lock_asset_quota(self.session)
            with self.session.begin_nested():
                rows = self._validate_rows(
                    [row["asset"] for row in record.rows],
                    record.mode,
                    max_assets=max_assets,
                    ensure_catalog=False,
                )
                if any(row["status"] != "valid" for row in rows):
                    raise AssetImportError("导入数据已变化，请重新预检", 409)
                asset_ids = self._apply_rows(rows, record.mode, import_id)
            record.rows = rows
            record.summary = summarize_rows(rows)
            record.status = "committed"
            record.committed_at = datetime.utcnow()
            record.committed_asset_ids = asset_ids
            record_audit(self.session, "asset_import_committed", {"import_id": import_id, "created": record.summary["create"], "updated": record.summary["update"]})
            self.session.commit()
            self.session.refresh(record)
            return record
        except (AssetImportError, CredentialServiceError, IntegrityError) as exc:
            if claimed is None:
                self.session.rollback()
                raise
            if isinstance(exc, AssetImportError) and claimed.rowcount != 1:
                raise
            detail = exc.detail if isinstance(exc, (AssetImportError, CredentialServiceError)) else "资产数据已变化，请重新预检"
            status_code = exc.status_code if isinstance(exc, (AssetImportError, CredentialServiceError)) else 409
            record.status = "failed"
            record.rows = rows
            record.summary = summarize_rows(rows)
            record_audit(self.session, "asset_import_commit_rejected", {"import_id": import_id, "reason": detail})
            self.session.commit()
            raise AssetImportError(detail, status_code) from exc

    def _validate_rows(
        self,
        raw_rows: list[dict[str, Any]],
        mode: str,
        max_assets: int | None = None,
        *,
        ensure_catalog: bool = True,
    ) -> list[dict[str, Any]]:
        if ensure_catalog:
            ensure_asset_catalog(self.session)
        rows: list[dict[str, Any]] = []
        seen_names: set[str] = set()
        seen_addresses: set[str] = set()
        seen_asset_ids: set[str] = set()
        for row_number, raw in enumerate(raw_rows, start=2):
            asset = normalize_row(raw)
            errors = validate_normalized_row(self.session, asset, mode)
            duplicate = asset["hostname"] in seen_names or asset["ip"] in seen_addresses
            if mode == "update" and asset["asset_id"] in seen_asset_ids:
                duplicate = True
            if duplicate:
                errors.append("导入文件内存在重复资产")
            if asset["hostname"]:
                seen_names.add(asset["hostname"])
            if asset["ip"]:
                seen_addresses.add(asset["ip"])
            if asset["asset_id"]:
                seen_asset_ids.add(asset["asset_id"])
            rows.append({"row_number": row_number, "action": mode, "status": "invalid" if errors else "valid", "errors": errors, "asset": asset})
        effective_limit = max_assets if max_assets is not None else None
        if effective_limit is not None:
            valid_creates = [row for row in rows if row["status"] == "valid" and row["action"] == "create"]
            current_count = int(self.session.scalar(select(func.count()).select_from(Asset)) or 0)
            if current_count + len(valid_creates) > effective_limit:
                for row in valid_creates:
                    row["status"] = "invalid"
                    row["errors"].append("许可证资产额度不足")
        return rows

    def _apply_rows(self, rows: list[dict[str, Any]], mode: str, import_id: str) -> list[str]:
        binding_repository = AssetCredentialBindingRepository(self.session)
        asset_ids: list[str] = []
        for row in rows:
            asset_data = row["asset"]
            platform = self.session.get(AssetPlatform, asset_data["platform_id"])
            node = self.session.scalar(select(AssetNode).where(AssetNode.path == asset_data["node_path"]))
            assert platform is not None and node is not None
            if mode == "create":
                asset = Asset(
                    asset_id=f"asset_{uuid4().hex}", hostname=asset_data["hostname"], ip=asset_data["ip"], ssh_port=asset_data["ssh_port"],
                    asset_type=platform.platform_id, platform_id=platform.platform_id, node_id=node.node_id, os_type=asset_data["os_type"], tags=asset_data["tags"], health_status="unknown",
                )
                self.session.add(asset)
                self.session.flush()
            else:
                asset = self.session.get(Asset, asset_data["asset_id"])
                assert asset is not None
                asset.hostname, asset.ip, asset.ssh_port = asset_data["hostname"], asset_data["ip"], asset_data["ssh_port"]
                asset.asset_type, asset.platform_id, asset.node_id = platform.platform_id, platform.platform_id, node.node_id
                asset.os_type, asset.tags = asset_data["os_type"], asset_data["tags"]
            if asset_data["credential_id"]:
                binding_repository.ensure_default_ssh_binding_in_transaction(asset.asset_id, asset_data["credential_id"])
            record_audit(self.session, "asset_import_row_applied", {"import_id": import_id, "asset_id": asset.asset_id, "action": mode})
            asset_ids.append(asset.asset_id)
        return asset_ids

    def _audit_and_commit(self, event_type: str, payload: dict[str, Any]) -> None:
        record_audit(self.session, event_type, payload)
        self.session.commit()


def parse_import_file(filename: str | None, content: bytes) -> list[dict[str, Any]]:
    if not filename:
        raise AssetImportError("必须提供导入文件")
    if len(content) > MAX_UPLOAD_BYTES:
        raise AssetImportError("导入文件不能超过 5 MiB", 413)
    suffix = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if suffix == "csv":
        try:
            values = list(csv.reader(io.StringIO(content.decode("utf-8-sig"), newline="")))
        except (UnicodeDecodeError, csv.Error) as exc:
            raise AssetImportError("CSV 必须是 UTF-8 编码") from exc
    elif suffix == "xlsx":
        try:
            workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=False, keep_vba=True)
        except Exception as exc:
            raise AssetImportError("XLSX 文件无效") from exc
        vba_archive = workbook.vba_archive
        try:
            if vba_archive is not None and "xl/vbaProject.bin" in vba_archive.namelist():
                raise AssetImportError("禁止包含宏或脚本的工作簿")
            sheet = workbook.active
            values = []
            for worksheet in workbook.worksheets:
                for row in worksheet.iter_rows():
                    item: list[Any] = []
                    for cell in row:
                        if cell.data_type == "f" or (isinstance(cell.value, str) and cell.value.lstrip().startswith("=")):
                            raise AssetImportError("禁止包含公式")
                        item.append(cell.value)
                    if worksheet is sheet:
                        values.append(item)
        finally:
            workbook.close()
            if vba_archive is not None:
                vba_archive.close()
    else:
        raise AssetImportError("仅支持 CSV 或 XLSX 文件")
    if not values:
        raise AssetImportError("导入文件不能为空")
    headers = [str(value).strip() if value is not None else "" for value in values[0]]
    validate_headers(headers)
    rows: list[dict[str, Any]] = []
    for source_row in values[1:]:
        padded = ["" if value is None else str(value).strip() for value in source_row[: len(headers)]]
        padded.extend([""] * (len(headers) - len(padded)))
        if not any(padded):
            continue
        if any(value.lstrip().startswith(FORMULA_PREFIXES) for value in padded):
            raise AssetImportError("禁止包含公式或公式样式内容")
        rows.append(dict(zip(headers, padded, strict=True)))
    if len(rows) > MAX_DATA_ROWS:
        raise AssetImportError("导入数据不能超过 500 行")
    if not rows:
        raise AssetImportError("导入文件没有数据行")
    return rows


def validate_headers(headers: list[str]) -> None:
    if len(headers) != len(set(headers)):
        raise AssetImportError("导入表头不能重复")
    if any(SECRET_HEADER_PATTERN.search(header) for header in headers):
        raise AssetImportError("导入表头不能包含密码、私钥或访问密钥")
    unknown = sorted(set(headers) - set(IMPORT_HEADERS))
    missing = sorted(set(IMPORT_HEADERS) - set(headers))
    if unknown or missing:
        raise AssetImportError("导入表头不匹配模板")


def normalize_row(raw: dict[str, Any]) -> dict[str, Any]:
    if "hostname" in raw:
        return {
            "asset_id": str(raw.get("asset_id", "")).strip(),
            "hostname": str(raw.get("hostname", "")).strip(),
            "ip": str(raw.get("ip", "")).strip(),
            "ssh_port": _integer(raw.get("ssh_port", "")),
            "platform_id": str(raw.get("platform_id", "")).strip(),
            "node_path": str(raw.get("node_path", "")).strip(),
            "os_type": str(raw.get("os_type", "")).strip() or "linux",
            "tags": [str(item).strip() for item in raw.get("tags", []) if str(item).strip()],
            "credential_id": str(raw.get("credential_id", "")).strip(),
        }
    tags = [item.strip() for item in str(raw.get("标签", "")).split(",") if item.strip()]
    return {
        "asset_id": str(raw.get("资产ID", "")).strip(),
        "hostname": str(raw.get("名称", "")).strip(),
        "ip": str(raw.get("地址", "")).strip(),
        "ssh_port": _integer(raw.get("端口", "")),
        "platform_id": str(raw.get("平台", "")).strip(),
        "node_path": str(raw.get("节点路径", "")).strip(),
        "os_type": str(raw.get("操作系统", "")).strip() or "linux",
        "tags": tags,
        "credential_id": str(raw.get("已有凭据ID", "")).strip(),
    }


def validate_normalized_row(session: Session, asset: dict[str, Any], mode: str) -> list[str]:
    errors: list[str] = []
    if not asset["hostname"]:
        errors.append("名称不能为空")
    try:
        ipaddress.ip_address(asset["ip"])
    except ValueError:
        errors.append("地址必须是有效 IP 地址")
    if not isinstance(asset["ssh_port"], int) or not 1 <= asset["ssh_port"] <= 65535:
        errors.append("端口必须在 1 到 65535 之间")
    if mode == "create":
        if asset["asset_id"]:
            errors.append("新建导入不能填写资产ID")
    else:
        if not asset["asset_id"]:
            errors.append("更新导入必须填写资产ID")
        elif session.get(Asset, asset["asset_id"]) is None:
            errors.append("资产ID不存在")
    platform = session.get(AssetPlatform, asset["platform_id"])
    if platform is None:
        errors.append("资产平台不存在")
    elif not platform.enabled:
        errors.append("资产平台已停用")
    node = session.scalar(select(AssetNode).where(AssetNode.path == asset["node_path"]))
    if node is None:
        errors.append("资产节点不存在")
    if asset["credential_id"]:
        credential = session.get(Credential, asset["credential_id"])
        if credential is None or not credential.is_active:
            errors.append("凭据不存在或已停用")
        elif not credential_supports_protocol(credential, "ssh"):
            errors.append("SSH 仅支持密码或私钥凭据")
        elif platform is not None and "ssh" not in {item.lower() for item in (platform.protocols or [])}:
            errors.append("资产平台不支持 SSH 协议")
    if asset["hostname"] and asset["ip"]:
        duplicate_query = select(Asset.asset_id).where((Asset.hostname == asset["hostname"]) | (Asset.ip == asset["ip"]))
        if mode == "update" and asset["asset_id"]:
            duplicate_query = duplicate_query.where(Asset.asset_id != asset["asset_id"])
        if session.scalar(duplicate_query) is not None:
            errors.append("资产名称或地址已存在")
    return errors


def summarize_rows(rows: list[dict[str, Any]]) -> dict[str, int]:
    valid = sum(1 for row in rows if row["status"] == "valid")
    return {"total": len(rows), "valid": valid, "invalid": len(rows) - valid, "create": sum(1 for row in rows if row["action"] == "create"), "update": sum(1 for row in rows if row["action"] == "update")}


def template_bytes(format: Literal["csv", "xlsx"]) -> tuple[bytes, str, str]:
    example = ["", "示例 Linux 主机", "192.0.2.10", 22, "host_linux", "默认组织", "linux", "示例", ""]
    if format == "csv":
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow(IMPORT_HEADERS)
        writer.writerow(example)
        return ("\ufeff" + output.getvalue()).encode("utf-8"), "text/csv; charset=utf-8", "资产导入模板.csv"
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "资产导入"
    sheet.append(IMPORT_HEADERS)
    sheet.append(example)
    output = io.BytesIO()
    workbook.save(output)
    return output.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "资产导入模板.xlsx"


def import_to_dict(record: AssetImport) -> dict[str, Any]:
    status = "expired" if record.status == "previewed" and record.expires_at <= datetime.utcnow() else record.status
    return {
        "import_id": record.import_id,
        "mode": record.mode,
        "status": status,
        "rows": record.rows,
        "summary": record.summary,
        "created_at": record.created_at.isoformat(),
        "expires_at": record.expires_at.isoformat(),
        "committed_at": record.committed_at.isoformat() if record.committed_at else None,
        "asset_ids": record.committed_asset_ids or [],
    }


def _integer(value: Any) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _lock_asset_quota(session: Session) -> None:
    if session.get_bind().dialect.name == "postgresql":
        session.execute(
            text("SELECT pg_advisory_xact_lock(:lock_id)"),
            {"lock_id": 7_243_691_337_246_801_921},
        )
