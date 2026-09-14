import asyncio
import logging
from time import perf_counter

from tenacity import (
    AsyncRetrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_random_exponential,
)

from app.agent.tools.base import AgentTool, ToolContext, ToolPolicy, ToolResult

logger = logging.getLogger(__name__)


class ToolGovernance:
    """Policy-aware boundary for every tool invocation."""

    def __init__(self, default_policy: ToolPolicy | None = None) -> None:
        self.default_policy = default_policy or ToolPolicy()
        self._semaphores: dict[str, asyncio.Semaphore] = {}

    async def execute(self, tool: AgentTool, arguments, context: ToolContext) -> ToolResult:
        policy = tool.policy or self.default_policy
        semaphore = self._semaphores.setdefault(
            tool.name, asyncio.Semaphore(policy.concurrency_limit)
        )
        started = perf_counter()
        try:
            async with semaphore:
                retrying = AsyncRetrying(
                    stop=stop_after_attempt(policy.max_attempts if policy.retryable else 1),
                    wait=wait_random_exponential(multiplier=0.2, max=2),
                    # Only policies marked retryable reach multiple attempts; those are
                    # read-only tools, so wrapped provider exceptions are also safe to retry.
                    retry=retry_if_exception_type(Exception),
                    reraise=True,
                )
                async for attempt in retrying:
                    with attempt:
                        async with asyncio.timeout(policy.timeout_seconds):
                            result = await tool.handler(arguments, context)
                        logger.info(
                            "tool_call_succeeded",
                            extra={
                                "_tool": tool.name,
                                "_attempt": attempt.retry_state.attempt_number,
                            },
                        )
                        return result
        except TimeoutError:
            error_code = "tool_timeout"
        except asyncio.CancelledError:
            logger.warning("tool_call_cancelled", extra={"_tool": tool.name})
            raise
        except Exception as exc:
            error_code = "tool_execution_failed"
            logger.warning(
                "tool_call_failed",
                extra={"_tool": tool.name, "_error_type": type(exc).__name__},
                exc_info=True,
            )
        return ToolResult(
            tool_name=tool.name,
            status="failed",
            content="工具暂时不可用。",
            data={
                "tool": tool.name,
                "status": "failed",
                "elapsed_ms": int((perf_counter() - started) * 1000),
            },
            error_code=error_code,
        )
