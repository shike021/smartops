from __future__ import annotations

from contextvars import ContextVar, Token
from dataclasses import dataclass
import re
from uuid import uuid4


_REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


@dataclass
class AuditRequestContext:
    request_id: str
    source_ip: str | None
    source: str = "api"
    actor_id: str | None = None
    actor_name: str = "系统"
    actor_role: str | None = None


_current_context: ContextVar[AuditRequestContext | None] = ContextVar("smartops_audit_context", default=None)


def normalize_request_id(value: str | None) -> str:
    candidate = (value or "").strip()
    if candidate and _REQUEST_ID_PATTERN.fullmatch(candidate):
        return candidate
    return uuid4().hex


def begin_request_context(request_id: str, source_ip: str | None) -> Token[AuditRequestContext | None]:
    return _current_context.set(AuditRequestContext(request_id=request_id, source_ip=source_ip))


def set_authenticated_actor(actor_id: int | str, actor_name: str, actor_role: str) -> None:
    context = _current_context.get()
    if context is None:
        return
    context.actor_id = str(actor_id)
    context.actor_name = actor_name
    context.actor_role = actor_role


def set_request_source(source: str) -> None:
    context = _current_context.get()
    if context is not None:
        context.source = source


def get_request_context() -> AuditRequestContext | None:
    return _current_context.get()


def end_request_context(token: Token[AuditRequestContext | None]) -> None:
    _current_context.reset(token)
