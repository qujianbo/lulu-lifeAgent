from app.services.travel.render import render_plan
from app.services.travel.schemas import TravelPlan
from app.services.travel.validator import normalize_plan, plan_total, validate_plan
from tests.travel_helpers import sample_plan


def _plan(**overrides) -> TravelPlan:
    data = sample_plan()
    data.update(overrides)
    return TravelPlan.model_validate(data)


def test_valid_plan_passes_checks() -> None:
    errors, _warnings = validate_plan(_plan(), max_days=7)

    assert errors == []


def test_missing_meal_and_too_many_areas_are_rejected() -> None:
    data = sample_plan()
    data["days"][0]["items"] = [
        {"time": "09:00", "title": "A", "area": "西湖", "kind": "sight"},
        {"time": "11:00", "title": "B", "area": "灵隐", "kind": "sight"},
        {"time": "15:00", "title": "C", "area": "西溪", "kind": "sight"},
    ]
    errors, _ = validate_plan(TravelPlan.model_validate(data), max_days=7)

    assert any("缺少用餐" in error for error in errors)
    assert any("片区" in error for error in errors)


def test_day_count_must_match_dates() -> None:
    data = sample_plan()
    data["days"] = data["days"][:2]

    errors, _ = validate_plan(TravelPlan.model_validate(data), max_days=7)

    assert any("天数与日期跨度" in error for error in errors)


def test_budget_overrun_is_a_warning() -> None:
    plan = _plan(budget_cny=100)
    plan.budget_breakdown = {"餐饮": 480, "交通": 900}
    _errors, warnings = validate_plan(plan, max_days=7)

    assert any("超过预算" in warning for warning in warnings)
    assert plan_total(plan) == 1380


def test_normalize_sorts_items_and_drops_duplicates() -> None:
    data = sample_plan()
    day = data["days"][0]
    day["items"] = [
        {"time": "12:00", "title": "午餐", "area": "西湖", "kind": "meal", "cost_cny": 80},
        {"time": "9:00", "title": "景点", "area": "西湖", "kind": "sight"},
        {"time": "10:00", "title": "景点", "area": "西湖", "kind": "sight"},
    ]
    plan, warnings = normalize_plan(TravelPlan.model_validate(data))

    assert [item.time for item in plan.days[0].items] == ["09:00", "12:00"]
    assert plan.days[0].weekday
    assert any("重复地点" in warning for warning in warnings)


def test_render_includes_days_budget_and_verify_items() -> None:
    rendered = render_plan(_plan())

    assert "Day 1" in rendered and "Day 3" in rendered
    assert "预算" in rendered and "¥1,080" in rendered
    assert "需你确认" in rendered and "周一闭馆" in rendered
    assert "行前清单" in rendered
