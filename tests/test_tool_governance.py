import asyncio
from datetime import UTC, datetime

from pydantic import BaseModel

from app.agent.tools.base import AgentTool, ToolContext, ToolPolicy, ToolResult
from app.agent.tools.governance import ToolGovernance


class EmptyArgs(BaseModel):
    pass


CONTEXT = ToolContext(None, None, "test", datetime.now(UTC), "UTC", [])


async def test_tool_governance_converts_timeout_to_failed_result() -> None:
    async def slow_handler(args, context):
        await asyncio.sleep(0.05)
        return ToolResult("slow", "success", "ok", {})

    tool = AgentTool(
        "slow",
        "slow",
        EmptyArgs,
        slow_handler,
        ToolPolicy(timeout_seconds=0.001),
    )

    result = await ToolGovernance().execute(tool, EmptyArgs(), CONTEXT)

    assert result.status == "failed"
    assert result.error_code == "tool_timeout"


async def test_tool_governance_retries_retryable_read_tool() -> None:
    calls = 0

    async def flaky_handler(args, context):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ConnectionError("temporary")
        return ToolResult("read", "success", "ok", {})

    tool = AgentTool(
        "read",
        "read",
        EmptyArgs,
        flaky_handler,
        ToolPolicy(max_attempts=2, retryable=True),
    )

    result = await ToolGovernance().execute(tool, EmptyArgs(), CONTEXT)

    assert result.status == "success"
    assert calls == 2
