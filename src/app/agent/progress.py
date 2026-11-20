"""Request-scoped progress events for streaming chat responses.

The sink is set by the SSE endpoint and used by tool execution to publish
human-readable planning steps. Without a sink (JSON endpoints, CLI usage) all
emissions are no-ops.
"""

from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import Any

ProgressSink = Callable[[dict[str, Any]], Awaitable[None]]
progress_sink: ContextVar[ProgressSink | None] = ContextVar("chat_progress_sink", default=None)

TOOL_LABELS: dict[str, str] = {
    "weather_query": "查询天气",
    "market_overview": "查看大盘",
    "market_quote": "查询行情",
    "market_hotspots": "查看热门板块",
    "commodity_quote": "查询商品价格",
    "todo_create": "创建待办",
    "todo_query": "查询待办",
    "todo_update": "修改待办",
    "todo_complete": "完成待办",
    "todo_delete": "删除待办",
    "memo_create": "记录备忘",
    "memo_query": "查询备忘",
    "memory_save": "保存记忆",
    "memory_query": "查询记忆",
    "memory_delete": "删除记忆",
    "briefing_preview": "生成简报",
    "news_tech_ai": "获取科技资讯",
    "news_commodities": "获取商品资讯",
    "web_search": "搜索网页",
    "life_advice": "查人生建议",
    "travel_plan_create": "规划行程",
    "travel_plan_revise": "修改行程",
    # Sub-agent tools.
    "get_weather": "查询天气",
    "validate_itinerary": "校验行程",
    "finalize_itinerary": "生成方案",
    "write_todos": "更新计划",
}


def tool_label(name: str) -> str:
    return TOOL_LABELS.get(name, name)


async def emit_progress(payload: dict[str, Any]) -> None:
    sink = progress_sink.get()
    if sink is not None:
        await sink(payload)
