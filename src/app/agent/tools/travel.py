"""Outer agent tools that expose travel planning to the planner."""

import logging
from datetime import date, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field

from app.agent.tools.base import AgentTool, ToolContext, ToolPolicy, ToolResult
from app.config import Settings
from app.services.travel import TravelConstraints, TravelResult, TravelService

logger = logging.getLogger(__name__)


class TravelCreateArgs(BaseModel):
    destination: str = Field(min_length=1, max_length=80, description="目的地城市或地区")
    start_date: str | None = Field(
        default=None,
        max_length=10,
        description="出发日期 YYYY-MM-DD；没说日期时留空",
    )
    days: int | None = Field(default=None, ge=1, le=10, description="行程天数，1–10")
    travelers: int = Field(default=1, ge=1, le=20)
    budget_cny: int | None = Field(default=None, ge=100, le=10_000_000)
    interests: list[str] = Field(default_factory=list, max_length=8)
    pace: Literal["relaxed", "standard", "packed"] = "standard"
    origin: str | None = Field(default=None, max_length=80)
    raw_text: str = Field(default="", max_length=2000, description="用户原始需求，保真传入")


class TravelReviseArgs(BaseModel):
    instruction: str = Field(
        min_length=1,
        max_length=500,
        description="用户对上一版行程的修改要求，例如「第 2 天下午换成室内」",
    )


def build_travel_tools(settings: Settings) -> list[AgentTool]:
    policy = ToolPolicy(
        timeout_seconds=settings.travel_agent_timeout_seconds,
        max_attempts=1,
        concurrency_limit=2,
    )
    return [
        AgentTool(
            name="travel_plan_create",
            description=(
                "规划旅行行程，生成逐日安排、预算与行前清单。需要目的地；"
                "日期与天数至少提供一个，都没有时向用户追问；不要默认用户所在城市。"
            ),
            args_model=TravelCreateArgs,
            handler=lambda args, ctx: _create(settings, args, ctx),
            policy=policy,
        ),
        AgentTool(
            name="travel_plan_revise",
            description=(
                "修改刚生成的行程。用户说换地点、换顺序、加一天、减一天时使用；"
                "只传修改要求，不需要重复目的地和日期。"
            ),
            args_model=TravelReviseArgs,
            handler=lambda args, ctx: _revise(settings, args, ctx),
            policy=policy,
        ),
    ]


async def _create(
    settings: Settings, args: BaseModel, ctx: ToolContext
) -> ToolResult:
    parsed = args if isinstance(args, TravelCreateArgs) else TravelCreateArgs.model_validate(args)
    today = ctx.now.astimezone(ZoneInfo(ctx.timezone)).date()
    start = _parse_date(parsed.start_date)
    if parsed.start_date and start is None:
        return _clarify(
            "travel_plan_create",
            "日期格式没看懂，请告诉我是哪一天出发，例如 2026-11-20。",
            missing=["start_date"],
        )
    days = parsed.days
    if start is None and days is None:
        return _clarify(
            "travel_plan_create",
            "想去哪一天出发、玩几天？告诉我日期或天数，我就能开始规划。",
            missing=["start_date", "days"],
        )
    if start is None:
        start = _next_saturday(today)
    if days is None:
        days = 3
    if days > settings.travel_max_days:
        return _clarify(
            "travel_plan_create",
            f"目前最多支持 {settings.travel_max_days} 天的行程。要不要缩短天数，或拆成两次规划？",
            missing=["days"],
        )
    if start < today:
        return _clarify(
            "travel_plan_create",
            "这个日期已经过去了，请告诉我新的出发日期。",
            missing=["start_date"],
        )
    constraints = TravelConstraints(
        destination=parsed.destination.strip(),
        origin=parsed.origin,
        start_date=start,
        days=days,
        travelers=parsed.travelers,
        budget_cny=parsed.budget_cny,
        interests=[item.strip() for item in parsed.interests if item.strip()],
        pace=parsed.pace,
    )
    result = await TravelService(settings).run(ctx=ctx, constraints=constraints)
    return _result("travel_plan_create", result)


async def _revise(
    settings: Settings, args: BaseModel, ctx: ToolContext
) -> ToolResult:
    parsed = args if isinstance(args, TravelReviseArgs) else TravelReviseArgs.model_validate(args)
    previous = _latest_plan(ctx.history)
    if previous is None:
        return _clarify(
            "travel_plan_revise",
            "我没有找到可以修改的上一版行程。请把行程贴回来，或重新说一次目的地和时间。",
            missing=["previous_plan"],
        )
    result = await TravelService(settings).run(
        ctx=ctx,
        constraints=None,
        mode="revise",
        previous_plan=previous,
        instruction=parsed.instruction,
    )
    return _result("travel_plan_revise", result)


def _result(tool: str, result: TravelResult) -> ToolResult:
    status = {
        "created": "success",
        "updated": "success",
        "needs_clarification": "needs_clarification",
        "failed": "failed",
    }[result.status]
    data = {
        "tool": tool,
        "status": status,
        "message": result.message,
        "rendered": result.rendered,
        "summary": result.summary,
        "plan_id": result.plan_id,
        "warnings": result.warnings,
        "progress_summary": result.progress_summary,
        "direct": True,
        "llm_metrics": result.llm_metrics,
    }
    return ToolResult(tool, status, result.message, data)


def _clarify(tool: str, message: str, *, missing: list[str]) -> ToolResult:
    data = {
        "tool": tool,
        "status": "needs_clarification",
        "message": message,
        "missing": missing,
        "direct": True,
    }
    return ToolResult(tool, "needs_clarification", message, data)


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        return None


def _next_saturday(today: date) -> date:
    ahead = (5 - today.weekday()) % 7
    return today + timedelta(days=ahead or 7)


def _latest_plan(history: tuple[dict, ...]) -> str | None:
    for item in reversed(history):
        if item.get("role") != "assistant":
            continue
        entities = item.get("related_entities") or []
        if any(entry.get("type") == "travel_plan" for entry in entities if isinstance(entry, dict)):
            content = str(item.get("content") or "").strip()
            if content:
                return content
    return None
