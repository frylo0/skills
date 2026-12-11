"""Markdown rendering. The only place that decides what the report looks like."""
from __future__ import annotations

import statistics
from datetime import datetime
from pathlib import Path

from .findings import Finding, k, pct, plural, usd
from .metrics import Scope

AREA = {"money": "деньги", "time": "время", "quality": "качество"}


def date_short(ms: int) -> str:
    try:
        return datetime.fromtimestamp(ms / 1000).strftime("%d.%m")
    except (OverflowError, OSError, ValueError):
        return "?"


def _hours(minutes: float) -> str:
    if minutes >= 90:
        return f"{minutes / 60:.1f} ч"
    return f"{minutes:.0f} мин"


def totals_line(scope: Scope) -> str:
    chats = len(scope.roots)
    parts = [
        f"{chats} {plural(chats, 'чат', 'чата', 'чатов')}",
        f"{scope.steps} шагов",
        usd(scope.cost),
        f"контекст медиана {k(scope.median_prompt)} (пик {k(scope.peak_prompt)})",
    ]
    if scope.compactions:
        parts.append(f"компакций {scope.compactions}")
    return " · ".join(parts)


def _session_numbers(scope: Scope) -> str:
    ttft = [t for m in scope.metrics for t in m.ttft_ms]
    gen = [g for m in scope.metrics for g in m.gen_ms]
    tool_seconds = sum(sum(m.tool_seconds.values()) for m in scope.metrics)
    bits = [
        f"fresh_in {k(scope.fresh_in)}",
        f"cache_read {k(scope.cache_read)}",
        f"out {k(scope.out)}",
        f"reasoning {k(scope.reasoning)}",
        f"ttft {statistics.median(ttft) / 1000:.1f}s" if ttft else "ttft -",
        f"gen {_hours(sum(gen) / 60000)}",
        f"tools {_hours(tool_seconds / 60)}",
    ]
    return " · ".join(bits)


def _postponed_section(rows: list[dict]) -> list[str]:
    lines = ["## Отложенные", ""]
    for row in rows:
        project = Path(row["project"]).name or row["project"]
        text = row["text"] or "(без описания)"
        tail = "" if row["in_db"] else " · нет в БД"
        lines.append(
            f"- **{date_short(row['date'])}** `{project}` · "
            f"`{row['sid'][:12]}` · «{text}»{tail}"
        )
    lines.append("")
    return lines


def render(
    scope: Scope,
    findings: list[Finding],
    *,
    title: str,
    subtitle: str,
    top: int = 5,
    show_all: bool = False,
    minute_rate: float = 0.25,
    session: bool = False,
    postponed: list[dict] | None = None,
) -> str:
    lines = [f"# {title}", "", subtitle, ""]

    if session:
        lines.append(_session_numbers(scope))
        lines.append("")

    if postponed:
        lines.extend(_postponed_section(postponed))

    if not findings:
        lines.append("## Проблемы")
        lines.append("")
        lines.append("_По этим правилам потерь не видно: расход и время выглядят ровно._")
        return "\n".join(lines)

    shown = findings if show_all else findings[:top]
    lines.append("## Проблемы")
    lines.append("")

    for i, f in enumerate(shown, 1):
        lines.append(
            f"{i}. **[{AREA.get(f.area, f.area)}] {f.title}.** {f.evidence}"
        )
        lines.append(f"   → {f.fix}")
        lines.append("")

    total_impact = sum(f.impact(minute_rate) for f in findings)
    shown_impact = sum(f.impact(minute_rate) for f in shown)

    if len(shown) < len(findings):
        rest = ", ".join(f.title.lower() for f in findings[len(shown):])
        share = shown_impact / total_impact if total_impact else 0
        lines.append(
            f"_Показаны {len(shown)} из {len(findings)}. Эти {len(shown)} — "
            f"≈{pct(share)} найденных потерь. Ещё {len(findings) - len(shown)}: {rest}. "
            "Полный список — `--all-findings`._"
        )
    else:
        lines.append(f"_Найдено {len(findings)}; показаны все._")

    return "\n".join(lines)


def totals_for_json(scope: Scope) -> dict:
    return {
        "chats": len(scope.roots),
        "steps": scope.steps,
        "cost_usd": round(scope.cost, 4),
        "fresh_input": scope.fresh_in,
        "cache_read": scope.cache_read,
        "output": scope.out,
        "reasoning": scope.reasoning,
        "prompt_volume": scope.prompt_volume,
        "median_prompt": scope.median_prompt,
        "peak_prompt": scope.peak_prompt,
        "compactions": scope.compactions,
        "static_tokens_total": scope.static_total,
        "tool_output_tokens": scope.tool_out_tokens,
        "prices_per_token": scope.prices,
    }
