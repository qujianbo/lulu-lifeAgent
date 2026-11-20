"""Assemble the isolated travel-planning agent."""

from langchain.agents import create_agent
from langchain.agents.middleware import (
    ModelCallLimitMiddleware,
    TodoListMiddleware,
    ToolCallLimitMiddleware,
)
from langchain_core.tools import BaseTool

from app.config import Settings
from app.services.travel.model import build_travel_model
from app.services.travel.prompt import (
    TRAVEL_SYSTEM_PROMPT,
    TRAVEL_TODO_PROMPT,
    TRAVEL_TODO_TOOL_DESCRIPTION,
)


def build_travel_agent(settings: Settings, tools: list[BaseTool], *, model=None):
    middleware = [
        TodoListMiddleware(
            system_prompt=TRAVEL_TODO_PROMPT,
            tool_description=TRAVEL_TODO_TOOL_DESCRIPTION,
        ),
        ModelCallLimitMiddleware(
            run_limit=settings.travel_max_model_calls,
            exit_behavior="end",
        ),
    ]
    if any(tool.name == "web_search" for tool in tools):
        middleware.append(ToolCallLimitMiddleware(tool_name="web_search", run_limit=2))
    return create_agent(
        model=model or build_travel_model(settings),
        tools=tools,
        system_prompt=TRAVEL_SYSTEM_PROMPT,
        middleware=middleware,
        name="travel_planner",
    )
