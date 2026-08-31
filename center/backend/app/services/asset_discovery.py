from __future__ import annotations

import asyncio
import base64
import os
import socket
import ssl
import struct
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Protocol
from urllib import error as urllib_error
from urllib import request as urllib_request
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from center.backend.app.models import (
    Asset,
    AssetCredentialBinding,
    AssetDiscoveryJob,
    AssetEndpoint,
    AssetPlatform,
    Credential,
)
from center.backend.app.services.asset_catalog import ensure_asset_catalog
from center.backend.app.services.audit import record_audit
from center.backend.app.services.credentials import open_credential_secret


DISCOVERY_TERMINAL_STATUSES = frozenset({"succeeded", "partial", "failed"})


@dataclass(frozen=True)
class ProbeContext:
    asset_id: str
    host: str
    port: int
    username: str
    auth_type: str
    secret: str = field(repr=False)


@dataclass(frozen=True)
class ProbeResult:
    protocol: str
    port: int
    login_succeeded: bool
    system_detected: bool
    os_family: str | None = None
    os_name: str | None = None
    os_version: str | None = None
    failure_category: str | None = None
    tls: bool = False

    @classmethod
    def authenticated(
        cls,
        protocol: str,
        port: int,
        *,
        os_family: str | None = None,
        os_name: str | None = None,
        os_version: str | None = None,
        failure_category: str | None = None,
        tls: bool = False,
    ) -> ProbeResult:
        return cls(
            protocol=protocol,
            port=port,
            login_succeeded=True,
            system_detected=bool(os_family or os_name),
            os_family=os_family,
            os_name=os_name,
            os_version=os_version,
            failure_category=failure_category,
            tls=tls,
        )

    @classmethod
    def failed(
        cls,
        protocol: str,
        port: int,
        failure_category: str,
        *,
        tls: bool = False,
    ) -> ProbeResult:
        return cls(
            protocol=protocol,
            port=port,
            login_succeeded=False,
            system_detected=False,
            failure_category=failure_category,
            tls=tls,
        )


class DiscoveryAdapter(Protocol):
    protocol: str
    port: int

    def probe(self, context: ProbeContext) -> ProbeResult:
        ...


class SSHDiscoveryAdapter:
    protocol = "ssh"
    port = 0

    def probe(self, context: ProbeContext) -> ProbeResult:
        try:
            return asyncio.run(self._probe(context))
        except TimeoutError:
            return ProbeResult.failed(self.protocol, context.port, "timeout")
        except Exception as exc:  # pragma: no cover - exercised against live customer assets.
            return ProbeResult.failed(self.protocol, context.port, _network_failure_category(exc))

    async def _probe(self, context: ProbeContext) -> ProbeResult:
        import asyncssh

        if context.auth_type != "password":
            return ProbeResult.failed(self.protocol, context.port, "unsupported_auth_type")
        try:
            connection = await asyncio.wait_for(
                asyncssh.connect(
                    context.host,
                    port=context.port,
                    username=context.username,
                    password=context.secret,
                    known_hosts=None,
                ),
                timeout=8,
            )
        except asyncssh.PermissionDenied:
            return ProbeResult.failed(self.protocol, context.port, "auth_failed")
        except Exception as exc:
            return ProbeResult.failed(self.protocol, context.port, _network_failure_category(exc))

        async with connection:
            server_version = str(connection.get_server_version() or "").lower()
            if "routeros" in server_version or "mikrotik" in server_version:
                version = await _routeros_ssh_version(connection)
                return ProbeResult.authenticated(
                    self.protocol,
                    context.port,
                    os_family="routeros",
                    os_name="routeros",
                    os_version=version,
                )

            posix = await connection.run(
                "printf 'kernel='; uname -s 2>/dev/null; "
                "printf '\\nid='; ( . /etc/os-release 2>/dev/null; printf '%s' \"$ID\" ); "
                "printf '\\nversion='; ( . /etc/os-release 2>/dev/null; printf '%s' \"$VERSION_ID\" )",
                check=False,
                timeout=8,
            )
            values = _key_value_lines(posix.stdout or "")
            kernel = values.get("kernel", "").lower()
            if int(posix.exit_status or 0) == 0 and kernel:
                family = "linux" if kernel == "linux" else "unix"
                return ProbeResult.authenticated(
                    self.protocol,
                    context.port,
                    os_family=family,
                    os_name=(values.get("id") or family).lower(),
                    os_version=values.get("version") or None,
                )

            routeros = await connection.run("/system resource print without-paging", check=False, timeout=8)
            if int(routeros.exit_status or 0) == 0 and "version:" in (routeros.stdout or "").lower():
                return ProbeResult.authenticated(
                    self.protocol,
                    context.port,
                    os_family="routeros",
                    os_name="routeros",
                    os_version=_colon_value(routeros.stdout or "", "version"),
                )

            windows = await connection.run("cmd /c ver", check=False, timeout=8)
            if int(windows.exit_status or 0) == 0 and "windows" in (windows.stdout or "").lower():
                return ProbeResult.authenticated(
                    self.protocol,
                    context.port,
                    os_family="windows",
                    os_name="windows",
                    os_version=_bounded_version(windows.stdout or ""),
                )

            return ProbeResult.authenticated(
                self.protocol,
                context.port,
                failure_category="fingerprint_failed",
            )


class RouterOSAPITLSDiscoveryAdapter:
    protocol = "routeros_api_tls"
    port = 8729

    def probe(self, context: ProbeContext) -> ProbeResult:
        if context.auth_type != "password":
            return ProbeResult.failed(self.protocol, context.port, "unsupported_auth_type", tls=True)
        try:
            with socket.create_connection((context.host, context.port), timeout=8) as raw_socket:
                with _device_tls_context().wrap_socket(raw_socket, server_hostname=context.host) as connection:
                    connection.settimeout(8)
                    _ros_write_sentence(
                        connection,
                        ["/login", f"=name={context.username}", f"=password={context.secret}"],
                    )
                    login = _ros_read_reply(connection)
                    if login.get("status") != "done":
                        return ProbeResult.failed(self.protocol, context.port, "auth_failed", tls=True)
                    _ros_write_sentence(connection, ["/system/resource/print", "=.proplist=version,platform,board-name"])
                    resource = _ros_read_reply(connection)
                    if resource.get("status") != "done":
                        return ProbeResult.authenticated(
                            self.protocol,
                            context.port,
                            failure_category="fingerprint_failed",
                            tls=True,
                        )
                    return ProbeResult.authenticated(
                        self.protocol,
                        context.port,
                        os_family="routeros",
                        os_name="routeros",
                        os_version=resource.get("version"),
                        tls=True,
                    )
        except ssl.SSLCertVerificationError:
            return ProbeResult.failed(self.protocol, context.port, "tls_untrusted", tls=True)
        except TimeoutError:
            return ProbeResult.failed(self.protocol, context.port, "timeout", tls=True)
        except Exception as exc:  # pragma: no cover - exercised against live customer assets.
            return ProbeResult.failed(self.protocol, context.port, _network_failure_category(exc), tls=True)


class WinRMHTTPSDiscoveryAdapter:
    protocol = "winrm_https"
    port = 5986

    _IDENTIFY = b"""<?xml version="1.0" encoding="UTF-8"?>
<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"
 xmlns:wsmid="http://schemas.dmtf.org/wbem/wsman/identity/1/wsmanidentity.xsd"
 xmlns:wsa="http://schemas.xmlsoap.org/ws/2004/08/addressing">
 <s:Header><wsa:To>http://schemas.xmlsoap.org/ws/2004/08/addressing/role/anonymous</wsa:To>
 <wsa:Action s:mustUnderstand="true">http://schemas.dmtf.org/wbem/wsman/identity/1/wsmanidentity/Identify</wsa:Action>
 <wsa:MessageID>uuid:smartops-asset-discovery</wsa:MessageID></s:Header>
 <s:Body><wsmid:Identify/></s:Body>
</s:Envelope>"""

    def probe(self, context: ProbeContext) -> ProbeResult:
        if context.auth_type != "password":
            return ProbeResult.failed(self.protocol, context.port, "unsupported_auth_type", tls=True)
        authorization = base64.b64encode(f"{context.username}:{context.secret}".encode()).decode()
        request = urllib_request.Request(
            f"https://{context.host}:{context.port}/wsman",
            data=self._IDENTIFY,
            method="POST",
            headers={
                "Authorization": f"Basic {authorization}",
                "Content-Type": "application/soap+xml;charset=UTF-8",
            },
        )
        try:
            with urllib_request.urlopen(request, timeout=8, context=_device_tls_context()) as response:
                payload = response.read(64_000).decode("utf-8", errors="replace")
            return ProbeResult.authenticated(
                self.protocol,
                context.port,
                os_family="windows",
                os_name="windows",
                os_version=_xml_value(payload, "ProductVersion"),
                tls=True,
            )
        except urllib_error.HTTPError as exc:
            category = "auth_failed" if exc.code in {401, 403} else "protocol_error"
            return ProbeResult.failed(self.protocol, context.port, category, tls=True)
        except ssl.SSLCertVerificationError:
            return ProbeResult.failed(self.protocol, context.port, "tls_untrusted", tls=True)
        except Exception as exc:  # pragma: no cover - exercised against live customer assets.
            return ProbeResult.failed(self.protocol, context.port, _network_failure_category(exc), tls=True)


def registered_discovery_adapters() -> list[DiscoveryAdapter]:
    """Return the fixed safe allowlist. No plaintext fallback or port scanning is performed."""

    return [SSHDiscoveryAdapter(), RouterOSAPITLSDiscoveryAdapter(), WinRMHTTPSDiscoveryAdapter()]


def run_asset_discovery_job(
    session: Session,
    job_id: str,
    *,
    adapters: list[DiscoveryAdapter] | None = None,
    now: datetime | None = None,
) -> dict[str, object]:
    current = _as_utc(now or datetime.now(timezone.utc))
    ensure_asset_catalog(session)
    job = _claim_job(session, job_id, current)
    if job is None:
        existing = session.get(AssetDiscoveryJob, job_id)
        return {
            "job_id": job_id,
            "status": existing.status if existing is not None else "ignored",
        }

    asset = session.get(Asset, job.asset_id)
    credential = session.get(Credential, job.credential_id)
    binding = session.get(AssetCredentialBinding, job.binding_id)
    if asset is None or credential is None or binding is None or not credential.is_active:
        return _finish_failed(session, job, asset, current, "discovery_state_invalid", [])

    try:
        envelope = open_credential_secret(credential)
        secret = envelope.get("secret", {}).get("password")
        if credential.auth_type != "password" or not isinstance(secret, str) or not secret:
            return _finish_failed(session, job, asset, current, "unsupported_auth_type", [])
    except Exception:
        return _finish_failed(session, job, asset, current, "credential_unavailable", [])

    summaries: list[dict[str, object]] = []
    for adapter in adapters or registered_discovery_adapters():
        target_port = job.requested_port if adapter.protocol == "ssh" else adapter.port
        context = ProbeContext(
            asset_id=asset.asset_id,
            host=asset.ip,
            port=target_port,
            username=credential.username,
            auth_type=credential.auth_type,
            secret=secret,
        )
        try:
            result = adapter.probe(context)
        except Exception as exc:
            result = ProbeResult.failed(adapter.protocol, target_port, _network_failure_category(exc))
        summaries.append(
            {
                "protocol": result.protocol,
                "port": result.port,
                "status": "authenticated" if result.login_succeeded else "failed",
                "failure_category": result.failure_category,
            }
        )
        if not result.login_succeeded:
            continue
        status = "succeeded" if result.system_detected else "partial"
        _promote_binding(session, asset, binding, result)
        _upsert_endpoint(session, asset.asset_id, result, current)
        _apply_system_fingerprint(session, asset, result)
        asset.health_status = "healthy" if status == "succeeded" else "warning"
        _complete_job(session, job, result, status, current, summaries)
        record_audit(
            session,
            "asset_discovery_completed",
            {
                "job_id": job.job_id,
                "batch_id": job.batch_id,
                "asset_id": asset.asset_id,
                "status": status,
                "protocol": result.protocol,
                "port": result.port,
                "os_family": result.os_family,
            },
            source="worker",
            action="asset.discovery",
            object_type="asset",
            object_id=asset.asset_id,
            result="success" if status == "succeeded" else "partial",
            summary="资产登录探测完成" if status == "succeeded" else "资产登录成功，系统类型待确认",
        )
        session.commit()
        return asset_discovery_job_to_dict(job)

    return _finish_failed(session, job, asset, current, "all_methods_failed", summaries)


def reset_failed_discovery_job(session: Session, asset_id: str) -> AssetDiscoveryJob:
    job = session.scalar(
        select(AssetDiscoveryJob)
        .where(AssetDiscoveryJob.asset_id == asset_id)
        .order_by(AssetDiscoveryJob.created_at.desc())
        .limit(1)
    )
    if job is None:
        raise ValueError("资产没有登录探测记录")
    if job.status != "failed":
        raise ValueError("仅失败的登录探测可以重试")
    job.status = "queued"
    job.attempts = 0
    job.last_enqueued_at = None
    job.lease_token = None
    job.lease_expires_at = None
    job.failure_category = None
    job.completed_at = None
    job.updated_at = datetime.now(timezone.utc)
    session.commit()
    return job


def asset_discovery_job_to_dict(job: AssetDiscoveryJob) -> dict[str, object]:
    return {
        "job_id": job.job_id,
        "batch_id": job.batch_id,
        "asset_id": job.asset_id,
        "requested_port": job.requested_port,
        "status": job.status,
        "detected_protocol": job.detected_protocol,
        "detected_port": job.detected_port,
        "detected_os_family": job.detected_os_family,
        "detected_os_name": job.detected_os_name,
        "detected_os_version": job.detected_os_version,
        "failure_category": job.failure_category,
        "attempts": job.attempt_summary or [],
        "created_at": _iso(job.created_at),
        "updated_at": _iso(job.updated_at),
        "completed_at": _iso(job.completed_at),
    }


def discovery_batch_to_dict(session: Session, batch_id: str) -> dict[str, object] | None:
    jobs = list(
        session.scalars(
            select(AssetDiscoveryJob)
            .where(AssetDiscoveryJob.batch_id == batch_id)
            .order_by(AssetDiscoveryJob.created_at, AssetDiscoveryJob.job_id)
        )
    )
    if not jobs:
        return None
    statuses = {job.status for job in jobs}
    if statuses <= {"succeeded"}:
        status = "succeeded"
    elif statuses & {"queued", "running"}:
        status = "running" if "running" in statuses else "queued"
    elif "failed" in statuses and statuses <= {"failed"}:
        status = "failed"
    else:
        status = "partial"
    return {"batch_id": batch_id, "status": status, "jobs": [asset_discovery_job_to_dict(job) for job in jobs]}


def _claim_job(session: Session, job_id: str, now: datetime) -> AssetDiscoveryJob | None:
    lease_token = f"lease_{uuid4().hex}"
    claimed = session.execute(
        update(AssetDiscoveryJob)
        .where(AssetDiscoveryJob.job_id == job_id, AssetDiscoveryJob.status == "queued")
        .values(
            status="running",
            attempts=AssetDiscoveryJob.attempts + 1,
            lease_token=lease_token,
            lease_expires_at=now + timedelta(seconds=60),
            updated_at=now,
        )
        .execution_options(synchronize_session=False)
        .returning(AssetDiscoveryJob.job_id)
    ).scalar_one_or_none()
    if claimed is None:
        session.rollback()
        return None
    session.commit()
    session.expire_all()
    return session.get(AssetDiscoveryJob, job_id)


def _promote_binding(
    session: Session,
    asset: Asset,
    binding: AssetCredentialBinding,
    result: ProbeResult,
) -> None:
    current_default = session.scalar(
        select(AssetCredentialBinding).where(
            AssetCredentialBinding.asset_id == asset.asset_id,
            AssetCredentialBinding.protocol == result.protocol,
            AssetCredentialBinding.is_default.is_(True),
        )
    )
    if current_default is not None and current_default.binding_id != binding.binding_id:
        current_default.is_default = False
        session.flush()
    binding.protocol = result.protocol
    binding.purpose = "default"
    binding.is_default = True
    if result.protocol == "ssh":
        asset.credential_id = binding.credential_id
        asset.ssh_port = result.port


def _upsert_endpoint(session: Session, asset_id: str, result: ProbeResult, now: datetime) -> None:
    endpoint = session.scalar(
        select(AssetEndpoint).where(
            AssetEndpoint.asset_id == asset_id,
            AssetEndpoint.protocol == result.protocol,
            AssetEndpoint.port == result.port,
        )
    )
    if endpoint is None:
        endpoint = AssetEndpoint(
            endpoint_id=f"endpoint_{uuid4().hex}",
            asset_id=asset_id,
            protocol=result.protocol,
            port=result.port,
            tls=result.tls,
            status="verified",
            details={},
            detected_at=now,
        )
        session.add(endpoint)
    else:
        endpoint.tls = result.tls
        endpoint.status = "verified"
        endpoint.detected_at = now


def _apply_system_fingerprint(session: Session, asset: Asset, result: ProbeResult) -> None:
    platform_id = {
        "linux": "host_linux",
        "unix": "host_unix",
        "windows": "windows_server",
        "routeros": "routeros",
    }.get((result.os_family or "").lower())
    if platform_id and session.get(AssetPlatform, platform_id) is not None:
        asset.asset_type = platform_id
        asset.platform_id = platform_id
    if result.os_name:
        asset.os_type = result.os_name[:64].lower()


def _complete_job(
    session: Session,
    job: AssetDiscoveryJob,
    result: ProbeResult,
    status: str,
    now: datetime,
    summaries: list[dict[str, object]],
) -> None:
    job.status = status
    job.detected_protocol = result.protocol
    job.detected_port = result.port
    job.detected_os_family = result.os_family
    job.detected_os_name = result.os_name
    job.detected_os_version = result.os_version
    job.failure_category = result.failure_category
    job.attempt_summary = summaries
    job.lease_token = None
    job.lease_expires_at = None
    job.updated_at = now
    job.completed_at = now


def _finish_failed(
    session: Session,
    job: AssetDiscoveryJob,
    asset: Asset | None,
    now: datetime,
    category: str,
    summaries: list[dict[str, object]],
) -> dict[str, object]:
    job.status = "failed"
    job.failure_category = category
    job.attempt_summary = summaries
    job.lease_token = None
    job.lease_expires_at = None
    job.updated_at = now
    job.completed_at = now
    if asset is not None:
        asset.health_status = "unreachable"
    record_audit(
        session,
        "asset_discovery_failed",
        {
            "job_id": job.job_id,
            "batch_id": job.batch_id,
            "asset_id": job.asset_id,
            "failure_category": category,
            "attempts": summaries,
        },
        source="worker",
        action="asset.discovery",
        object_type="asset",
        object_id=job.asset_id,
        result="failed",
        summary="资产登录探测失败",
    )
    session.commit()
    return asset_discovery_job_to_dict(job)


async def _routeros_ssh_version(connection) -> str | None:
    result = await connection.run("/system resource print without-paging", check=False, timeout=8)
    return _colon_value(result.stdout or "", "version") if int(result.exit_status or 0) == 0 else None


def _key_value_lines(value: str) -> dict[str, str]:
    pairs: dict[str, str] = {}
    for line in value.splitlines():
        key, separator, item = line.partition("=")
        if separator and key.strip() in {"kernel", "id", "version"}:
            pairs[key.strip()] = item.strip().strip('"')[:128]
    return pairs


def _colon_value(value: str, key: str) -> str | None:
    for line in value.splitlines():
        label, separator, item = line.partition(":")
        if separator and label.strip().lower() == key.lower():
            return item.strip()[:128] or None
    return None


def _bounded_version(value: str) -> str | None:
    normalized = " ".join(value.split())
    return normalized[:128] or None


def _xml_value(value: str, local_name: str) -> str | None:
    opening = f"<{local_name}>"
    closing = f"</{local_name}>"
    if opening in value and closing in value:
        return value.split(opening, 1)[1].split(closing, 1)[0].strip()[:128] or None
    for prefix in ("wsmid:", "wsman:"):
        opening = f"<{prefix}{local_name}>"
        closing = f"</{prefix}{local_name}>"
        if opening in value and closing in value:
            return value.split(opening, 1)[1].split(closing, 1)[0].strip()[:128] or None
    return None


def _device_tls_context() -> ssl.SSLContext:
    if os.getenv("SMARTOPS_DISCOVERY_ALLOW_UNVERIFIED_DEVICE_TLS", "false").lower() in {"1", "true", "yes"}:
        return ssl._create_unverified_context()
    return ssl.create_default_context()


def _network_failure_category(exc: Exception) -> str:
    name = type(exc).__name__.lower()
    if "permission" in name or "auth" in name:
        return "auth_failed"
    if "timeout" in name:
        return "timeout"
    if "certificate" in name or "ssl" in name:
        return "tls_error"
    if "refused" in name:
        return "connection_refused"
    if isinstance(exc, ConnectionRefusedError):
        return "connection_refused"
    return "connection_failed"


def _ros_write_sentence(connection: socket.socket, words: list[str]) -> None:
    for word in words:
        encoded = word.encode("utf-8")
        connection.sendall(_ros_encode_length(len(encoded)) + encoded)
    connection.sendall(b"\x00")


def _ros_read_reply(connection: socket.socket) -> dict[str, str]:
    result: dict[str, str] = {}
    while True:
        words = _ros_read_sentence(connection)
        if not words:
            continue
        marker = words[0]
        if marker == "!trap":
            return {"status": "trap"}
        for word in words[1:]:
            if word.startswith("=") and "=" in word[1:]:
                key, value = word[1:].split("=", 1)
                if key in {"version", "platform", "board-name"}:
                    result[key] = value[:128]
        if marker == "!done":
            result["status"] = "done"
            return result


def _ros_read_sentence(connection: socket.socket) -> list[str]:
    words: list[str] = []
    while True:
        length = _ros_read_length(connection)
        if length == 0:
            return words
        words.append(_recv_exact(connection, length).decode("utf-8", errors="replace"))


def _ros_encode_length(length: int) -> bytes:
    if length < 0x80:
        return bytes([length])
    if length < 0x4000:
        return struct.pack(">H", length | 0x8000)
    if length < 0x200000:
        value = length | 0xC00000
        return value.to_bytes(3, "big")
    if length < 0x10000000:
        return struct.pack(">I", length | 0xE0000000)
    return b"\xF0" + struct.pack(">I", length)


def _ros_read_length(connection: socket.socket) -> int:
    first = _recv_exact(connection, 1)[0]
    if first < 0x80:
        return first
    if first < 0xC0:
        return ((first & 0x3F) << 8) | _recv_exact(connection, 1)[0]
    if first < 0xE0:
        tail = _recv_exact(connection, 2)
        return ((first & 0x1F) << 16) | int.from_bytes(tail, "big")
    if first < 0xF0:
        tail = _recv_exact(connection, 3)
        return ((first & 0x0F) << 24) | int.from_bytes(tail, "big")
    if first == 0xF0:
        return int.from_bytes(_recv_exact(connection, 4), "big")
    raise ValueError("unsupported RouterOS API word length")


def _recv_exact(connection: socket.socket, length: int) -> bytes:
    chunks = bytearray()
    while len(chunks) < length:
        chunk = connection.recv(length - len(chunks))
        if not chunk:
            raise ConnectionError("connection closed")
        chunks.extend(chunk)
    return bytes(chunks)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


__all__ = [
    "DiscoveryAdapter",
    "ProbeContext",
    "ProbeResult",
    "asset_discovery_job_to_dict",
    "discovery_batch_to_dict",
    "registered_discovery_adapters",
    "reset_failed_discovery_job",
    "run_asset_discovery_job",
]
