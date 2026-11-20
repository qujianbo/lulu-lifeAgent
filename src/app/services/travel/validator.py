"""Deterministic itinerary checks that keep model output executable."""

from datetime import date, timedelta

from app.services.travel.schemas import WEEKDAYS, DayPlan, TravelPlan


def normalize_plan(plan: TravelPlan) -> tuple[TravelPlan, list[str]]:
    """Apply safe, lossless repairs before validation and rendering."""
    repaired = plan.model_copy(deep=True)
    warnings: list[str] = []
    seen_titles: set[str] = set()
    for day in repaired.days:
        day.weekday = WEEKDAYS[day.date.weekday()]
        day.items.sort(key=lambda item: _minutes(item.time))
        unique_items = []
        for item in day.items:
            key = item.title.strip()
            if key in seen_titles:
                warnings.append(f"已去掉重复地点：{key}")
                continue
            seen_titles.add(key)
            unique_items.append(item)
        day.items = unique_items
        day.theme = day.theme.strip()
        day.areas = [area.strip() for area in day.areas if area.strip()]
    repaired.verify_list = _dedupe(repaired.verify_list)
    repaired.assumptions = _dedupe(repaired.assumptions)
    return repaired, warnings


def validate_plan(
    plan: TravelPlan,
    *,
    max_days: int,
    today: date | None = None,
) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    today = today or date.today()

    span = (plan.end_date - plan.start_date).days + 1
    if span < 1:
        errors.append("结束日期早于开始日期。")
    if span > max_days:
        errors.append(f"行程最多支持 {max_days} 天，当前为 {span} 天。")
    if len(plan.days) != span:
        errors.append(f"行程天数与日期跨度不一致：日期跨 {span} 天，日程有 {len(plan.days)} 天。")
    if plan.start_date < today:
        errors.append("开始日期早于今天。")
    if plan.start_date > today + timedelta(days=365):
        errors.append("开始日期超过一年，暂不支持。")

    for index, day in enumerate(plan.days):
        expected = plan.start_date + timedelta(days=index)
        if day.date != expected:
            errors.append(f"第 {index + 1} 天日期应为 {expected.isoformat()}。")
        if not 2 <= len(day.items) <= 6:
            errors.append(f"第 {index + 1} 天安排了 {len(day.items)} 项，应为 2–6 项。")
        if not any(item.kind == "meal" for item in day.items):
            errors.append(f"第 {index + 1} 天缺少用餐安排。")
        areas = {item.area.strip() for item in day.items if item.area.strip()}
        areas.update(day.areas)
        if len(areas) > 2 and not any(item.kind == "transit" for item in day.items):
            errors.append(f"第 {index + 1} 天涉及 {len(areas)} 个片区，同一天最多 2 个。")
        errors.extend(_check_times(index, day))
        if not day.theme:
            warnings.append(f"第 {index + 1} 天缺少主题。")

    errors.extend(_check_budget(plan, warnings))
    return errors, warnings


def plan_total(plan: TravelPlan) -> int:
    if plan.budget_breakdown:
        return sum(int(value) for value in plan.budget_breakdown.values())
    return sum(
        (item.cost_cny or 0) * plan.travelers for day in plan.days for item in day.items
    )


def _check_times(index: int, day: DayPlan) -> list[str]:
    errors: list[str] = []
    previous = -1
    for item in day.items:
        minutes = _minutes(item.time)
        if minutes < 0:
            errors.append(f"第 {index + 1} 天时间格式无效：{item.time}。")
            continue
        if minutes < previous:
            errors.append(f"第 {index + 1} 天时间顺序错误：{item.time}。")
        previous = minutes
        if item.end_time and _minutes(item.end_time) <= minutes:
            errors.append(f"第 {index + 1} 天「{item.title}」结束时间早于开始时间。")
    starts = [_minutes(item.time) for item in day.items if _minutes(item.time) >= 0]
    if starts and min(starts) < 7 * 60:
        errors.append(f"第 {index + 1} 天开始时间早于 07:00。")
    if starts and max(starts) > 23 * 60:
        errors.append(f"第 {index + 1} 天安排晚于 23:00。")
    return errors


def _check_budget(plan: TravelPlan, warnings: list[str]) -> list[str]:
    errors: list[str] = []
    if any(value < 0 for value in plan.budget_breakdown.values()):
        errors.append("预算分项不能为负数。")
    total = plan_total(plan)
    item_total = sum(
        (item.cost_cny or 0) * plan.travelers for day in plan.days for item in day.items
    )
    if plan.budget_cny is not None and total > plan.budget_cny * 1.15:
        warnings.append(
            f"估算 {total} 元，超过预算 {plan.budget_cny} 元；已按紧凑方案压缩。"
        )
    if item_total and plan.budget_breakdown:
        if abs(item_total - total) > max(300, total * 0.3):
            warnings.append("逐项花费与预算分项差异较大，请核对。")
    if not plan.budget_breakdown:
        warnings.append("未提供预算分项，已按逐项花费估算。")
    return errors


def _minutes(value: str) -> int:
    try:
        hour_text, minute_text = value.split(":", 1)
        hour, minute = int(hour_text), int(minute_text)
    except (ValueError, AttributeError):
        return -1
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return -1
    return hour * 60 + minute


def _dedupe(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        text = value.strip()
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result
