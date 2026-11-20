"""Shared builders for travel tests (not collected by pytest)."""

from datetime import date, timedelta


def sample_plan(
    *,
    start: date | None = None,
    days: int = 3,
    travelers: int = 2,
    budget: int | None = 5000,
) -> dict:
    start = start or (date.today() + timedelta(days=1))
    end = start + timedelta(days=days - 1)
    day_items = []
    for index in range(days):
        current = start + timedelta(days=index)
        day_items.append(
            {
                "date": current.isoformat(),
                "theme": f"第 {index + 1} 天主题",
                "areas": ["西湖"],
                "items": [
                    {
                        "time": "09:00",
                        "title": f"景点 {index + 1}",
                        "area": "西湖",
                        "kind": "sight",
                        "duration_min": 90,
                        "cost_cny": 0,
                        "verify": ["开放时间以官方为准"],
                    },
                    {
                        "time": "12:00",
                        "title": f"午餐 {index + 1}",
                        "area": "西湖",
                        "kind": "meal",
                        "cost_cny": 80,
                    },
                ],
            }
        )
    return {
        "title": f"测试 {days} 天行程",
        "destination": "杭州",
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "travelers": travelers,
        "budget_cny": budget,
        "pace": "standard",
        "days": day_items,
        "budget_breakdown": {"餐饮": 480, "交通": 600},
        "packing": ["身份证", "充电宝"],
        "booking_checklist": ["提前预约博物馆"],
        "verify_list": ["部分展馆周一闭馆"],
        "assumptions": ["默认公共交通出行"],
    }
