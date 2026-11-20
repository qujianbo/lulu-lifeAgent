"""Deterministic Markdown rendering for saved/streamed itineraries."""

from app.services.travel.schemas import PACE_LABELS, TravelPlan
from app.services.travel.validator import plan_total


def render_plan(plan: TravelPlan) -> str:
    total = plan_total(plan)
    headline = plan.title.strip()
    date_range = (
        f"{_short(plan.start_date)} {plan.days[0].weekday if plan.days else ''} — "
        f"{_short(plan.end_date)} {plan.days[-1].weekday if plan.days else ''}"
    )
    lines = [
        f"### {headline}",
        f"{date_range} · {plan.travelers} 人 · {PACE_LABELS.get(plan.pace, plan.pace)} · "
        f"预算约 ¥{total:,}",
        "",
    ]
    for index, day in enumerate(plan.days, start=1):
        weather = f"（{day.weather}）" if day.weather else ""
        theme = f" · {day.theme}" if day.theme else ""
        lines.append(f"**Day {index} · {_short(day.date)} {day.weekday}{theme}**{weather}")
        for item in day.items:
            lines.append(f"- {_line_for(item)}")
        if day.notes:
            lines.append(f"  {day.notes}")
        lines.append("")

    if plan.budget_breakdown:
        parts = " · ".join(f"{key} ¥{value:,}" for key, value in plan.budget_breakdown.items())
        lines.append(f"**预算**：{parts}，合计约 ¥{total:,}")
    else:
        lines.append(f"**预算**：约 ¥{total:,}（按逐项花费估算）")
    if plan.packing:
        lines.append(f"**行前清单**：{'、'.join(plan.packing)}")
    if plan.booking_checklist:
        lines.append(f"**预订清单**：{'；'.join(plan.booking_checklist)}")
    verify = _verify_items(plan)
    if verify:
        lines.append("**需你确认**：")
        lines.extend(f"- {item}" for item in verify)
    if plan.assumptions:
        lines.append(f"**默认假设**：{'；'.join(plan.assumptions)}")
    return "\n".join(lines).strip()


def _line_for(item) -> str:
    parts = [item.title.strip()]
    if item.detail:
        parts.append(item.detail.strip())
    if item.duration_min:
        parts.append(f"约 {item.duration_min} 分钟")
    if item.cost_cny:
        parts.append(f"人均 ¥{item.cost_cny}")
    if item.booking:
        parts.append(f"预订：{item.booking}")
    detail = "；".join(part for part in parts[1:] if part)
    return f"{item.time} {parts[0]}" + (f"（{detail}）" if detail else "")


def _verify_items(plan: TravelPlan) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    candidates = [
        *plan.verify_list,
        *(text for day in plan.days for item in day.items for text in item.verify),
    ]
    for value in candidates:
        text = value.strip()
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result


def _short(value) -> str:
    return value.strftime("%m/%d")
