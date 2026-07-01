from __future__ import annotations


def build_approval_message(title: str, approval_url: str, risk_level: str) -> dict[str, str]:
    return {
        "title": title,
        "risk_level": risk_level,
        "approval_url": approval_url,
    }

