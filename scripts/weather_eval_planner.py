"""Run a weather evaluation query through the application's first planner decision."""

import asyncio
import json
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from app.agent.planner import ToolCallingPlanner
from app.agent.skills import shared_catalog
from app.agent.tools.builtin import build_tool_registry
from app.config import get_settings
from app.services.llm.deepseek import DeepSeekProvider


def make_live_planner() -> ToolCallingPlanner:
    """Use the configured DeepSeek or LiteLLM provider with all enabled tools."""
    return ToolCallingPlanner(DeepSeekProvider(get_settings()), build_tool_registry())


class _PlannerAtTime(ToolCallingPlanner):
    def __init__(self, planner: ToolCallingPlanner, now: datetime) -> None:
        super().__init__(planner.llm, planner.registry, max_attempts=planner.max_attempts)
        if now.utcoffset() is None:
            raise ValueError("weather planner evaluation requires a timezone-aware timestamp")
        self.current_time = now.astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M %A")

    def _build_prompt(self, **kwargs: Any) -> str:
        # Keep the production prompt, with a per-case clock for dates in the fixture.
        payload = json.loads(super()._build_prompt(**kwargs))
        payload["current_time"] = self.current_time
        return json.dumps(payload, ensure_ascii=False)


async def run_planner_case(
    case: dict[str, Any], planner: ToolCallingPlanner, *, now: datetime
) -> dict[str, Any]:
    """Observe the real planner output without executing the selected tool."""
    message = case["query"].strip()[:2000]
    if not message:
        raise ValueError("a planner case needs a non-empty query")
    context = {
        "conversation_history": case.get("history") or [],
        "pending_action": case.get("pending_action"),
    }
    settings = get_settings()
    if settings.skills_enabled:
        catalog = shared_catalog(
            settings.skills_directories,
            max_skills=settings.skills_max_loaded,
            character_budget=settings.skills_character_budget,
        )
        context["skills"] = await asyncio.to_thread(catalog.select, message)
    decision = await _PlannerAtTime(planner, now).plan(message=message, context=context)
    return {
        "action": decision.action,
        "tool_name": decision.tool_name,
        "arguments": decision.arguments,
        "question": decision.question,
        "llm_metrics": decision.llm_metrics,
    }
