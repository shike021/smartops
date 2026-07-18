from __future__ import annotations

from html import escape
from typing import Any


def build_weekly_report_markdown(stats: dict[str, Any]) -> str:
    lines = [
        "# SmartOps 运维周报",
        f"- 统计周期：{stats.get('week_label', '未知')}",
        f"- 系统发现问题：{stats.get('problems_found', 0)} 个",
        f"- 处理问题：{stats.get('problems_handled', 0)} 个",
        f"- 人工操作：{stats.get('manual_operations_count', 0)} 次",
        "",
        "## 人工操作记录",
    ]
    operations = stats.get("manual_operations") or []
    if operations:
        lines.extend(
            f"- {item.get('created_at', '-')} · {item.get('actor_name', '未知用户')}：{item.get('summary', item.get('action', '操作'))}（{_result(item.get('result'))}）"
            for item in operations
        )
    else:
        lines.append("- 本周没有人工操作记录")
    if not stats.get("has_data"):
        lines.extend(["", "本周没有发现或处理问题，也没有人工操作记录。"])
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


def _result(value: str | None) -> str:
    return {"success": "成功", "failed": "失败", "skipped": "已跳过", "neutral": "已记录"}.get(value or "neutral", "已记录")
