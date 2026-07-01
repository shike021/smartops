from __future__ import annotations


def build_weekly_report_markdown(stats: dict[str, int]) -> str:
    return "\n".join(
        [
            "# Weekly SmartOps Health Report",
            f"- Assets: {stats.get('assets', 0)}",
            f"- Incidents: {stats.get('incidents', 0)}",
            f"- Action Runs: {stats.get('action_runs', 0)}",
            f"- Collection Runs: {stats.get('collection_runs', 0)}",
        ]
    )

