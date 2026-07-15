from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy.orm import Session

from center.backend.app.collector.runner import CommandOutput
from center.backend.app.models import Asset, Credential
from center.backend.app.services.credentials import decrypt_secret_ref


@dataclass(frozen=True)
class SSHConnectionConfig:
    asset_id: str
    host: str
    port: int
    username: str
    auth_type: str
    secret: str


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
            connection_kwargs["client_keys"] = [asyncssh.import_private_key(config.secret)]
        else:
            return CommandOutput(stdout="", stderr=f"unsupported SSH auth type: {config.auth_type}", exit_code=1)

        async with asyncssh.connect(**connection_kwargs) as connection:
            result = await connection.run(command, check=False, timeout=timeout)
        return CommandOutput(stdout=result.stdout or "", stderr=result.stderr or "", exit_code=int(result.exit_status or 0))


def resolve_ssh_connection_config(session: Session, asset_id: str) -> SSHConnectionConfig | CommandOutput:
    asset = session.get(Asset, asset_id)
    if asset is None:
        return CommandOutput(stdout="", stderr=f"asset not found for SSH execution: {asset_id}", exit_code=1)
    if not asset.credential_id:
        return CommandOutput(stdout="", stderr=f"asset has no SSH credential: {asset_id}", exit_code=1)

    credential = session.get(Credential, asset.credential_id)
    if credential is None:
        return CommandOutput(stdout="", stderr=f"SSH credential not found: {asset.credential_id}", exit_code=1)

    try:
        secret = decrypt_secret_ref(credential.encrypted_secret)
    except ValueError as exc:
        return CommandOutput(stdout="", stderr=f"SSH credential cannot be opened: {exc}", exit_code=1)

    return SSHConnectionConfig(
        asset_id=asset.asset_id,
        host=asset.ip,
        port=asset.ssh_port,
        username=credential.username,
        auth_type=credential.auth_type,
        secret=secret,
    )
