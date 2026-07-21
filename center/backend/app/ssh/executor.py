from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session

from center.backend.app.collector.runner import CommandOutput
from center.backend.app.models import Asset, AssetCredentialBinding, Credential
from center.backend.app.services.credentials import open_credential_secret


@dataclass(frozen=True)
class SSHConnectionConfig:
    asset_id: str
    host: str
    port: int
    username: str
    auth_type: str
    secret: str
    passphrase: str | None = None


class SSHRemoteRunner(Protocol):
    def run(self, config: SSHConnectionConfig, command: str, timeout: int) -> CommandOutput:
        ...


class DatabaseSSHCommandExecutor:
    def __init__(self, session: Session, runner: SSHRemoteRunner) -> None:
        self.session = session
        self.runner = runner

    def __call__(self, asset_id: str, command: str, timeout: int) -> CommandOutput:
        config_or_error = resolve_ssh_connection_config(self.session, asset_id)
        if isinstance(config_or_error, CommandOutput):
            return config_or_error
        return self.runner.run(config_or_error, command, timeout)


class AsyncSSHRemoteRunner:
    def run(self, config: SSHConnectionConfig, command: str, timeout: int) -> CommandOutput:
        try:
            return asyncio.run(self._run(config, command, timeout))
        except TimeoutError:
            return CommandOutput(stdout="", stderr=f"SSH command timed out after {timeout}s", exit_code=124)
        except Exception as exc:  # pragma: no cover - exercised against real customer SSH targets.
            return CommandOutput(stdout="", stderr=f"SSH command failed: {exc}", exit_code=1)

    async def _run(self, config: SSHConnectionConfig, command: str, timeout: int) -> CommandOutput:
        import asyncssh

        connection_kwargs: dict[str, object] = {
            "host": config.host,
            "port": config.port,
            "username": config.username,
            "known_hosts": None,
        }
        if config.auth_type == "password":
            connection_kwargs["password"] = config.secret
        elif config.auth_type == "private_key":
            secret = config.secret
            if "-----BEGIN OPENSSH PRIVATE KEY-----" in secret and "\n" not in secret:
                lines = []
                parts = secret.split("-----")
                for part in parts:
                    if part.strip():
                        if "BEGIN OPENSSH PRIVATE KEY" in part or "END OPENSSH PRIVATE KEY" in part:
                            lines.append(f"-----{part.strip()}-----")
                        else:
                            content = part.strip()
                            for i in range(0, len(content), 70):
                                lines.append(content[i:i+70])
                secret = "\n".join(lines) + "\n"
            connection_kwargs["client_keys"] = [asyncssh.import_private_key(secret, passphrase=config.passphrase)]
        else:
            return CommandOutput(stdout="", stderr=f"unsupported SSH auth type: {config.auth_type}", exit_code=1)

        async with asyncssh.connect(**connection_kwargs) as connection:
            result = await connection.run(command, check=False, timeout=timeout)
        return CommandOutput(stdout=result.stdout or "", stderr=result.stderr or "", exit_code=int(result.exit_status or 0))


def resolve_ssh_connection_config(session: Session, asset_id: str, binding_id: str | None = None) -> SSHConnectionConfig | CommandOutput:
    asset = session.get(Asset, asset_id)
    if asset is None:
        return CommandOutput(stdout="", stderr=f"asset not found for SSH execution: {asset_id}", exit_code=1)
    bindings = list(session.scalars(select(AssetCredentialBinding).where(AssetCredentialBinding.asset_id == asset_id)))
    binding: AssetCredentialBinding | None = None
    if binding_id is not None:
        binding = next((item for item in bindings if item.binding_id == binding_id), None)
        if binding is None or binding.protocol != "ssh":
            return CommandOutput(stdout="", stderr="SSH credential binding not found", exit_code=1)
    elif bindings:
        binding = next((item for item in bindings if item.protocol == "ssh" and item.is_default), None)
        if binding is None:
            return CommandOutput(stdout="", stderr=f"asset has no default SSH credential binding: {asset_id}", exit_code=1)
    elif not asset.credential_id:
        return CommandOutput(stdout="", stderr=f"asset has no SSH credential: {asset_id}", exit_code=1)

    credential_id = binding.credential_id if binding is not None else asset.credential_id
    credential = session.get(Credential, credential_id)
    if credential is None:
        return CommandOutput(stdout="", stderr="SSH credential not found", exit_code=1)
    if not credential.is_active:
        return CommandOutput(stdout="", stderr="SSH credential is inactive", exit_code=1)

    try:
        envelope = open_credential_secret(credential)
        secret_fields = envelope["secret"]
        if not isinstance(secret_fields, dict):
            raise ValueError("credential secret is invalid")
        secret_key = "password" if credential.auth_type == "password" else "private_key"
        secret = secret_fields.get(secret_key)
        if not isinstance(secret, str):
            raise ValueError("credential secret is missing")
        passphrase = secret_fields.get("passphrase")
        if passphrase is not None and not isinstance(passphrase, str):
            raise ValueError("credential passphrase is invalid")
    except ValueError as exc:
        return CommandOutput(stdout="", stderr=f"SSH credential cannot be opened: {exc}", exit_code=1)

    return SSHConnectionConfig(
        asset_id=asset.asset_id,
        host=asset.ip,
        port=asset.ssh_port,
        username=binding.username_override if binding is not None and binding.username_override is not None else credential.username,
        auth_type=credential.auth_type,
        secret=secret,
        passphrase=passphrase,
    )
