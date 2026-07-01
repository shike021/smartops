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
            title="Nginx 5xx response detected",
            severity="high",
            predicate=lambda event: event.source_type == "nginx_access_5xx" or bool(re.search(r"\b5\d\d\b", event.message)),
        ),
        Rule(
            id="nginx_upstream_timeout",
            title="Nginx upstream timeout detected",
            severity="high",
            predicate=lambda event: event.source_type == "nginx_error_log" and "upstream timed out" in event.message.lower(),
        ),
        Rule(
            id="ssh_failed_password",
            title="SSH failed password detected",
            severity="medium",
            predicate=lambda event: event.source_type == "auth_log" and "failed password" in event.message.lower(),
        ),
        Rule(
            id="disk_usage_high",
            title="Disk usage above threshold",
            severity="medium",
            predicate=_disk_usage_high,
        ),
        Rule(
            id="service_inactive",
            title="Service inactive detected",
            severity="medium",
            predicate=lambda event: event.source_type == "host_status" and "inactive" in event.message.lower(),
        ),
    ]


def _disk_usage_high(event: LogEvent) -> bool:
    if event.source_type != "host_status":
        return False
    percentages = [int(match) for match in re.findall(r"(\d{2,3})%", event.message)]
    return any(percent >= 90 for percent in percentages)

