from __future__ import annotations


class GuardClient:
    def __init__(self, endpoint: str = "unix:///var/run/smartops-guard.sock") -> None:
        self.endpoint = endpoint

    def check_feature(self, license_status: str, feature_name: str) -> bool:
        if license_status == "active":
            return feature_name in {"read", "collection", "weekly_report", "asset_write", "ai_analysis", "playbook_execution"}
        if license_status == "grace":
            return feature_name in {"read", "collection", "weekly_report"}
        return feature_name == "read"

