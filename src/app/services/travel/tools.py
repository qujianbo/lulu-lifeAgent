"""LangChain tools available to the travel sub-agent (not to the outer agent)."""

import asyncio
import json
from datetime import date, timedelta
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
from langchain_core.tools import BaseTool, tool
from pydantic import ValidationError

from app.agent.tools.base import ToolContext
from app.config import Settings
from app.services.travel.render import render_plan
from app.services.travel.schemas import TravelPlan
from app.services.travel.validator import normalize_plan, plan_total, validate_plan
from app.services.weather.service import WeatherQuery, query_weather


def build_travel_tools(*, settings: Settings, ctx: ToolContext) -> list[BaseTool]:
    @tool
    async def get_weather(
        city: str, start_date: str = "", days: int = 1, province: str = ""
    ) -> str:
        """查询行程期间目的地天气（中央气象台，仅未来 7 天内有效）。"""
        return await _weather(ctx, city=city, province=province, start_date=start_date, days=days)

    @tool
    def validate_itinerary(plan: dict) -> str:
        """校验行程结构：日期、时间顺序、每日条目、片区数量与预算。返回 errors 供修正。"""
        return _validate(ctx, settings, plan)

    @tool
    def finalize_itinerary(plan: dict) -> str:
        """定稿行程：再次校验并渲染最终方案。只有本工具返回 ok=true 才算完成。"""
        return _finalize(ctx, settings, plan)

    tools: list[BaseTool] = [get_weather, validate_itinerary, finalize_itinerary]
    if settings.travel_web_search_enabled:
        @tool
        async def web_search(query: str, limit: int = 3) -> str:
            """仅在用户明确要求核验开放时间、票价等实时信息时搜索网页。"""
            return await _web_search(settings, query=query, limit=limit)

        tools.append(web_search)
    return tools


async def _weather(
    ctx: ToolContext, *, city: str, province: str, start_date: str, days: int
) -> str:
    today = ctx.now.astimezone(ZoneInfo(ctx.timezone)).date()
    try:
        start = date.fromisoformat(start_date) if start_date else today
    except ValueError:
        return _json({"status": "failed", "message": "start_date 需为 YYYY-MM-DD。"})
    days = max(1, min(days, 7))
    requests = []
    for offset in range(days):
        target = start + timedelta(days=offset)
        delta = (target - today).days
        if not 0 <= delta <= 6:
            requests.append(None)
            continue
        requests.append(
            (
                target,
                WeatherQuery(
                    city=city,
                    province=province,
                    mode="current" if delta == 0 else "forecast",
                    day_offset=delta,
                ),
            )
        )

    async with httpx.AsyncClient(timeout=4) as client:
        results = await asyncio.gather(
            *(query_weather(query, ctx.now, client) for query in requests if query),
            return_exceptions=True,
        )
    mapped = iter(results)
    payload = []
    for request in requests:
        if request is None:
            payload.append({"date": None, "status": "unavailable", "message": "超出 7 天预报范围"})
            continue
        target, _ = request
        result = next(mapped)
        if isinstance(result, Exception):
            payload.append({"date": target.isoformat(), "status": "failed", "message": "查询失败"})
        else:
            payload.append(
                {
                    "date": target.isoformat(),
                    "status": result.get("status"),
                    "message": str(result.get("message", ""))[:240],
                }
            )
    return _json({"status": "success", "city": city, "days": payload})


def _validate(ctx: ToolContext, settings: Settings, raw: dict) -> str:
    plan, error = _parse_plan(raw)
    if error:
        return _json({"ok": False, "errors": [error], "warnings": []})
    repaired, warnings = normalize_plan(plan)
    today = ctx.now.astimezone(ZoneInfo(ctx.timezone)).date()
    errors, more = validate_plan(repaired, max_days=settings.travel_max_days, today=today)
    return _json(
        {
            "ok": not errors,
            "errors": errors[:10],
            "warnings": (warnings + more)[:10],
            "total_cny": plan_total(repaired),
            "days": len(repaired.days),
        }
    )


def _finalize(ctx: ToolContext, settings: Settings, raw: dict) -> str:
    plan, error = _parse_plan(raw)
    if error:
        return _json({"ok": False, "errors": [error], "warnings": []})
    repaired, warnings = normalize_plan(plan)
    today = ctx.now.astimezone(ZoneInfo(ctx.timezone)).date()
    errors, more = validate_plan(repaired, max_days=settings.travel_max_days, today=today)
    if errors:
        return _json({"ok": False, "errors": errors[:10], "warnings": warnings[:10]})
    rendered = render_plan(repaired)
    total = plan_total(repaired)
    summary = (
        f"{repaired.destination} {len(repaired.days)} 天 · "
        f"{repaired.travelers} 人 · 约 ¥{total:,}"
    )
    return _json(
        {
            "ok": True,
            "plan_id": f"tp_{uuid4().hex[:12]}",
            "summary": summary,
            "rendered": rendered,
            "warnings": (warnings + more)[:10],
        }
    )


async def _web_search(settings: Settings, *, query: str, limit: int) -> str:
    from app.services.web_search import WebSearchService

    service = WebSearchService(
        provider=settings.web_search_provider,
        tavily_api_key=settings.tavily_api_key,
        google_api_key=settings.google_search_api_key,
        google_cx=settings.google_search_cx,
        timeout_seconds=settings.web_search_timeout_seconds,
    )
    result = await service.search(query, limit=max(1, min(limit, 5)))
    return _json(
        {
            "status": result.status,
            "message": result.message,
            "items": [
                {"title": item.title, "link": item.link, "snippet": item.snippet[:200]}
                for item in result.items
            ],
        }
    )


def _parse_plan(raw: dict) -> tuple[TravelPlan | None, str | None]:
    try:
        return TravelPlan.model_validate(raw), None
    except ValidationError as exc:
        first = exc.errors()[0] if exc.errors() else {}
        location = ".".join(str(part) for part in first.get("loc", ())) or "plan"
        return None, f"行程结构不合法（{location}）：{first.get('msg', '参数错误')}"


def _json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, default=str)
