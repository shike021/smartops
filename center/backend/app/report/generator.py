from __future__ import annotations


def build_weekly_report_markdown(stats: dict[str, int]) -> str:
    return "\n".join(
        [
            "# SmartOps 周健康报告",
            f"- 资产数量：{stats.get('assets', 0)}",
            f"- 未处理事件：{stats.get('incidents', 0)}",
            f"- 执行记录：{stats.get('action_runs', 0)}",
            f"- 采集运行：{stats.get('collection_runs', 0)}",
            f"- 失败执行：{stats.get('failed_action_runs', 0)}",
            f"- 失败采集：{stats.get('failed_collection_runs', 0)}",
        ]
    )
