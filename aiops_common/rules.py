from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable


@dataclass(frozen=True)
class LogEvent:
    asset_id: str
    source_type: str
    timestamp: datetime
    severity: str
    message: str
    event_id: str | None = None


@dataclass(frozen=True)
class Rule:
    id: str
    title: str
    severity: str
    predicate: Callable[[LogEvent], bool]


@dataclass(frozen=True)
class Incident:
    incident_id: str
    rule_id: str
    title: str
    severity: str
    status: str
    asset_ids: list[str]
    related_events: list[LogEvent] = field(default_factory=list)


class RuleEngine:
    def __init__(self, rules: list[Rule]) -> None:
        self.rules = rules

    def evaluate(self, events: list[LogEvent]) -> list[Incident]:
        incidents: list[Incident] = []
        for rule in self.rules:
            matched = [event for event in events if rule.predicate(event)]
            if not matched:
                continue
            asset_ids = sorted({event.asset_id for event in matched})
            incidents.append(
                Incident(
                    incident_id=f"inc_{rule.id}_{asset_ids[0]}",
                    rule_id=rule.id,
                    title=rule.title,
                    severity=rule.severity,
                    status="open",
                    asset_ids=asset_ids,
                    related_events=matched,
                )
            )
        return incidents


def default_rules() -> list[Rule]:
    return [
        Rule(
            id="nginx_5xx_detected",
            title="Nginx 5xx 响应异常",
            severity="high",
            predicate=_nginx_5xx_detected,
        ),
        Rule(
            id="nginx_upstream_timeout",
            title="Nginx 上游超时",
            severity="high",
            predicate=lambda event: event.source_type == "nginx_error_log" and "upstream timed out" in event.message.lower(),
        ),
        Rule(
            id="nginx_service_inactive",
            title="Nginx 服务未运行",
            severity="high",
            predicate=lambda event: _service_check_failed(event, "nginx_service_status"),
        ),
        Rule(
            id="nginx_config_invalid",
            title="Nginx 配置验证失败",
            severity="high",
            predicate=lambda event: _config_check_failed(event, "nginx_config_status"),
        ),
        Rule(
            id="caddy_5xx_detected",
            title="Caddy 5xx 响应异常",
            severity="high",
            predicate=_caddy_5xx_detected,
        ),
        Rule(
            id="caddy_upstream_error",
            title="Caddy 上游服务异常",
            severity="high",
            predicate=_caddy_upstream_error,
        ),
        Rule(
            id="caddy_tls_certificate_error",
            title="Caddy TLS 证书异常",
            severity="medium",
            predicate=_caddy_tls_certificate_error,
        ),
        Rule(
            id="caddy_service_inactive",
            title="Caddy 服务未运行",
            severity="high",
            predicate=lambda event: _service_check_failed(event, "caddy_service_status"),
        ),
        Rule(
            id="caddy_config_invalid",
            title="Caddy 配置验证失败",
            severity="high",
            predicate=lambda event: _config_check_failed(event, "caddy_config_status"),
        ),
        Rule(
            id="ssh_failed_password",
            title="SSH 密码登录失败",
            severity="medium",
            predicate=lambda event: event.source_type == "auth_log" and "failed password" in event.message.lower(),
        ),
        Rule(
            id="disk_usage_high",
            title="磁盘使用率超过阈值",
            severity="medium",
            predicate=_disk_usage_high,
        ),
    ]


def _nginx_5xx_detected(event: LogEvent) -> bool:
    return event.source_type == "nginx_access_5xx" and bool(re.search(r"\b5\d\d\b", event.message))


def _caddy_5xx_detected(event: LogEvent) -> bool:
    if event.source_type != "caddy_access_5xx":
        return False
    return bool(re.search(r'"status"\s*:\s*5\d\d|\b5\d\d\b', event.message))


def _caddy_upstream_error(event: LogEvent) -> bool:
    if event.source_type not in {"caddy_error_log", "caddy_journal"}:
        return False
    lower = event.message.lower()
    return any(
        token in lower
        for token in (
            "reverse_proxy",
            "dial tcp",
            "connect: connection refused",
            "upstream",
            " 502",
            " 503",
            " 504",
        )
    )


def _caddy_tls_certificate_error(event: LogEvent) -> bool:
    if event.source_type not in {"caddy_error_log", "caddy_journal"}:
        return False
    lower = event.message.lower()
    return any(token in lower for token in ("tls", "certificate", "acme")) and any(
        token in lower for token in ("error", "failed", "unable", "denied")
    )


def _disk_usage_high(event: LogEvent) -> bool:
    if event.source_type != "host_status":
        return False
    percentages = [int(match) for match in re.findall(r"(\d{2,3})%", event.message)]
    return any(percent >= 90 for percent in percentages)


def _service_check_failed(event: LogEvent, source_type: str) -> bool:
    if event.source_type != source_type:
        return False
    lower = event.message.lower()
    return _has_nonzero_exit_code(event.message) or bool(re.search(r"\b(inactive|failed|deactivating|unknown)\b", lower))


def _config_check_failed(event: LogEvent, source_type: str) -> bool:
    if event.source_type != source_type:
        return False
    lower = event.message.lower()
    return _has_nonzero_exit_code(event.message) or any(
        token in lower
        for token in (
            "test failed",
            "syntax error",
            "invalid configuration",
            "adapting config",
            "validation failed",
            "emerg",
        )
    )


def _has_nonzero_exit_code(message: str) -> bool:
    match = re.search(r"\bSMARTOPS_EXIT_CODE\s*=\s*(-?\d+)\b", message)
    return match is not None and int(match.group(1)) != 0
