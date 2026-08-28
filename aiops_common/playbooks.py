from __future__ import annotations

import copy
import ipaddress
import re
from dataclasses import dataclass
from typing import Any, Callable

from aiops_common.crypto import canonical_json


class PlaybookError(ValueError):
    pass


@dataclass(frozen=True)
class PlaybookStep:
    id: str
    command: str
    timeout: int
    expected_stdout: str | None = None


@dataclass(frozen=True)
class PlaybookParam:
    type: str
    allowed: list[str]
    default: str | None = None


@dataclass(frozen=True)
class Playbook:
    id: str
    name: str
    asset_types: list[str]
    risk_level: str
    requires_approval: bool
    params: dict[str, PlaybookParam]
    precheck: list[PlaybookStep]
    execute: list[PlaybookStep]
    postcheck: list[PlaybookStep]

    def render_commands(self, supplied_params: dict[str, str]) -> list[str]:
        params = self._resolve_params(supplied_params)
        steps = [*self.precheck, *self.execute, *self.postcheck]
        return [_render_template(step.command, params) for step in steps]

    def _resolve_params(self, supplied_params: dict[str, str]) -> dict[str, str]:
        resolved: dict[str, str] = {}
        for name, schema in self.params.items():
            value = supplied_params.get(name, schema.default)
            if value is None:
                raise PlaybookError(f"missing required playbook param: {name}")
            if schema.type == "enum" and value not in schema.allowed:
                raise PlaybookError(f"invalid value for {name}")
            if schema.type == "network_target":
                value = validate_network_target(value)
            elif schema.type != "enum":
                raise PlaybookError(f"unsupported playbook param type: {schema.type}")
            resolved[name] = value
        return resolved


def load_playbook(raw: dict[str, Any], verify_signature: Callable[[dict[str, Any], str], bool]) -> Playbook:
    signature = str(raw.get("signature") or "")
    payload = copy.deepcopy(raw)
    payload.pop("signature", None)

    if not signature or not verify_signature(payload, signature):
        raise PlaybookError("playbook signature verification failed")

    risk_level = str(raw.get("risk_level") or "")
    if risk_level not in {"R0", "R1"}:
        raise PlaybookError("registered Playbooks support only R0 or R1 risk")
    if risk_level == "R0" and bool(raw.get("requires_approval", True)):
        raise PlaybookError("R0 Playbooks must not require approval")

    params = {
        name: PlaybookParam(
            type=str(schema.get("type", "")),
            allowed=list(schema.get("allowed", [])),
            default=schema.get("default"),
        )
        for name, schema in dict(raw.get("params") or {}).items()
    }

    playbook = Playbook(
        id=str(raw["id"]),
        name=str(raw["name"]),
        asset_types=list(raw.get("asset_types") or []),
        risk_level=risk_level,
        requires_approval=bool(raw.get("requires_approval", True)),
        params=params,
        precheck=_load_steps(raw.get("precheck") or []),
        execute=_load_steps(raw.get("execute") or []),
        postcheck=_load_steps(raw.get("postcheck") or []),
    )

    validation_params = {
        name: schema.default or ("example.com" if schema.type == "network_target" else "")
        for name, schema in params.items()
    }
    for command in playbook.render_commands(validation_params):
        _reject_dangerous_command(command)

    return playbook


def payload_signature(payload: dict[str, Any], secret: str) -> str:
    from aiops_common.crypto import hmac_signature

    return hmac_signature(canonical_json(payload), secret)


def verify_payload_signature(payload: dict[str, Any], signature: str, secret: str) -> bool:
    from aiops_common.crypto import constant_time_equal

    return constant_time_equal(signature, payload_signature(payload, secret))


def validate_network_target(value: str) -> str:
    """Return a shell-safe IP/FQDN or reject the value before template rendering."""

    candidate = str(value).strip()
    if not candidate or len(candidate) > 253 or candidate != value or candidate.startswith("-"):
        raise PlaybookError("invalid network target")
    if re.fullmatch(r"[0-9A-Fa-f:.]+", candidate):
        try:
            ipaddress.ip_address(candidate)
            return candidate
        except ValueError:
            pass
    if candidate.endswith("."):
        candidate = candidate[:-1]
    labels = candidate.split(".")
    if len(labels) < 2 or any(
        not label
        or len(label) > 63
        or re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?", label) is None
        for label in labels
    ):
        raise PlaybookError("invalid network target")
    return candidate.lower()


def _load_steps(raw_steps: list[dict[str, Any]]) -> list[PlaybookStep]:
    return [
        PlaybookStep(
            id=str(step["id"]),
            command=str(step["command"]),
            timeout=int(step.get("timeout", 30)),
            expected_stdout=step.get("expected_stdout"),
        )
        for step in raw_steps
    ]


def _render_template(command: str, params: dict[str, str]) -> str:
    rendered = command
    for key, value in params.items():
        rendered = rendered.replace("{{" + key + "}}", value)
    return rendered


def _reject_dangerous_command(command: str) -> None:
    forbidden = [
        r"\brm\s+-rf\b",
        r"\bmkfs\b",
        r"\bfdisk\b",
        r"\biptables\s+-F\b",
        r"\bnft\s+flush\s+ruleset\b",
        r"\b(curl|wget)\b.*\|\s*sh\b",
        r"\bchmod\s+777\s+/\b",
        r"\buser(add|mod)\b",
        r"\bssh-keygen\b",
        r"\breboot\b",
        r"\bshutdown\b",
    ]
    if any(re.search(pattern, command) for pattern in forbidden):
        raise PlaybookError(f"dangerous command is not allowed: {command}")
