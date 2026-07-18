from __future__ import annotations

from html import escape
from typing import Any


def build_weekly_report_markdown(stats: dict[str, Any]) -> str:
    inspection_rate = _rate(stats.get("inspection_success_rate"))
    approval_average = _duration(stats.get("approval_average_decision_seconds"))
    lines = [
        "# SmartOps 周健康报告",
        f"- 统计周期：{stats.get('week_label', '未知')}",
        f"- 健康评分：{stats.get('health_score', 0)}",
        "",
        "## 巡检",
        f"- 巡检成功率：{inspection_rate}",
        f"- 巡检资产：{stats.get('inspection_total_assets', 0)}",
        f"- 成功资产：{stats.get('inspection_success_assets', 0)}",
        "",
        "## 事件与审批",
        f"- 新增事件：{stats.get('incidents_opened', 0)}",
        f"- 已解决事件：{stats.get('incidents_resolved', 0)}",
        f"- 审批数量：{stats.get('approvals', 0)}",
        f"- 平均审批时长：{approval_average}",
        "",
        "## 执行与验证",
        f"- 执行数量：{stats.get('actions_total', 0)}",
        f"- 成功执行：{stats.get('actions_successful', 0)}",
        f"- 验证通过：{stats.get('actions_verified', 0)}",
        "",
        "## 失败原因",
    ]
    failure_reasons = stats.get("failure_reasons") or {}
    if failure_reasons:
        lines.extend(f"- {reason}：{count}" for reason, count in sorted(failure_reasons.items()))
    else:
        lines.append("- 本周无失败记录")
    if not stats.get("has_data"):
        lines.extend(["", "本周暂无可统计的运维活动。"])

    # Keep the original summary labels for existing list/run consumers.
    lines.extend(
        [
            "",
            "## 兼容摘要",
            f"- 资产数量：{stats.get('assets', 0)}",
            f"- 未处理事件：{stats.get('incidents', 0)}",
            f"- 执行记录：{stats.get('action_runs', 0)}",
            f"- 采集运行：{stats.get('collection_runs', 0)}",
            f"- 失败执行：{stats.get('failed_action_runs', 0)}",
            f"- 失败采集：{stats.get('failed_collection_runs', 0)}",
        ]
    )
    return "\n".join(lines)


def render_safe_report_html(markdown: str) -> str:
    parts = ["<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\"></head><body>"]
    in_list = False
    for raw_line in markdown.splitlines():
        line = raw_line.strip()
        if line.startswith("- "):
            if not in_list:
                parts.append("<ul>")
                in_list = True
            parts.append(f"<li>{escape(line[2:])}</li>")
            continue
        if in_list:
            parts.append("</ul>")
            in_list = False
        if line.startswith("# "):
            parts.append(f"<h1>{escape(line[2:])}</h1>")
        elif line.startswith("## "):
            parts.append(f"<h2>{escape(line[3:])}</h2>")
        elif line:
            parts.append(f"<p>{escape(line)}</p>")
    if in_list:
        parts.append("</ul>")
    parts.append("</body></html>")
    return "".join(parts)


def _rate(value: float | None) -> str:
    return "暂无数据" if value is None else f"{value:.2f}%"


def _duration(value: int | None) -> str:
    if value is None:
        return "暂无数据"
    if value < 60:
        return f"{value} 秒"
    return f"{value / 60:.1f} 分钟"
