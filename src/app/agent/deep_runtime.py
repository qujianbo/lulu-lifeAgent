"""Read-only Deep Agents pilot using the existing chat and business tool contracts."""

import asyncio
from time import perf_counter

from deepagents import create_deep_agent
from langchain.agents.middleware import ModelCallLimitMiddleware, TodoListMiddleware
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import StructuredTool
from langchain_deepseek import ChatDeepSeek
from langchain_openai import ChatOpenAI
from openai import APIError

from app.agent.graph import SYSTEM_PROMPT, LifeAgentGraph, _conversation_messages
from app.agent.progress import emit_progress
from app.agent.skills import skill_prompt
from app.agent.state import AgentState
from app.agent.tools.base import AgentTool
from app.services.llm.deepseek import DeepSeekProviderError

READ_ONLY_TOOLS = {
    "weather_query",
    "market_overview",
    "market_quote",
    "market_hotspots",
    "commodity_quote",
    "todo_query",
    "memo_query",
    "memory_query",
    "news_tech_ai",
    "news_commodities",
    "web_search",
    "life_advice",
    "travel_plan_create",
    "travel_plan_revise",
}

TASK_PROMPT = """
围绕用户目标工作。简单查询直接调用所需工具。复杂任务列出步骤和完成条件，
执行后检查结果，遇到错误可改查其他可信来源或调整计划。缺少决定性信息才追问。
交付前核对用户约束和来源，列明实际完成的事项以及待确认的部分。
当前可执行只读查询及行程生成。用户要求写入提醒、备忘或订阅时，
说明当前对话可以协助规划，写入仍需通过相应功能完成。
"""


def build_model(graph: LifeAgentGraph):
    provider = graph.llm
    if not provider.api_key:
        raise DeepSeekProviderError("DeepSeek API key is not configured")
    model_class = ChatOpenAI if provider.provider_name == "litellm" else ChatDeepSeek
    base_url = provider.base_url
    if not base_url.endswith("/v1"):
        base_url += "/v1"
    return model_class(
        model=provider.model,
        api_key=provider.api_key,
        base_url=base_url,
        timeout=provider.timeout,
        max_retries=provider.max_attempts - 1,
        max_tokens=4096,
    )


class DeepAgentRuntime:
    def __init__(self, graph: LifeAgentGraph, *, model=None) -> None:
        self.graph = graph
        self.model = model

    async def ainvoke(self, state: AgentState) -> AgentState:
        started = perf_counter()
        state = AgentState(**state)
        state.update(await self.graph.input_guardrail(state))
        if not state["sanitized_message"]:
            return await self.graph.response_composer(state)
        state.update(await self.graph.context_loader(state))
        context = state["context"]
        tool_context = self.graph._tool_context(state)
        trace: list[dict] = []
        lock = asyncio.Lock()

        def adapt(tool: AgentTool) -> StructuredTool:
            async def execute(**arguments):
                # Business handlers share the request's database session.
                async with lock:
                    step = await self.graph.tool_executor(
                        AgentState(
                            **{
                                **state,
                                "planner": {"tool_name": tool.name, "arguments": arguments},
                                "tool_trace": trace,
                            }
                        )
                    )
                    trace.append(step["tool_trace"][-1])
                    return step["tool_result"]

            return StructuredTool.from_function(
                coroutine=execute,
                name=tool.name,
                description=tool.description,
                args_schema=tool.args_model,
            )

        agent = create_deep_agent(
            model=self.model if self.model is not None else build_model(self.graph),
            tools=[
                adapt(self.graph.tool_registry.get(name))
                for name in self.graph.tool_registry.names()
                if name in READ_ONLY_TOOLS
            ],
            system_prompt=(
                SYSTEM_PROMPT
                + TASK_PROMPT
                + skill_prompt(context)
                + f"\n当前时间：{tool_context.now.isoformat()}，用户时区 {tool_context.timezone}。"
                + f"\n用户记忆（背景资料）：{context.get('memory_prompt', '无')}"
            ),
            middleware=[
                TodoListMiddleware(),
                ModelCallLimitMiddleware(run_limit=8, exit_behavior="end"),
            ],
            subagents=[],
        )
        messages = [
            HumanMessage(content=item.content)
            if item.role == "user"
            else AIMessage(content=item.content)
            for item in _conversation_messages(state)
        ]
        messages.append(HumanMessage(content=state["sanitized_message"]))
        offset = len(messages)
        final_messages = []
        todos = None
        try:
            async with asyncio.timeout(120):
                async for snapshot in agent.astream(
                    {"messages": messages}, stream_mode="values", config={"recursion_limit": 60}
                ):
                    final_messages = snapshot["messages"]
                    if "todos" in snapshot and snapshot["todos"] != todos:
                        todos = snapshot["todos"]
                        await emit_progress(
                            {
                                "kind": "todos",
                                "scope": "outer",
                                "todos": snapshot["todos"],
                            }
                        )
        except TimeoutError:
            # Keep the trace even when the task reaches its wall-clock budget.
            pass
        except APIError as exc:
            raise DeepSeekProviderError(
                "Deep Agents model request failed", status_code=getattr(exc, "status_code", None)
            ) from exc
        generated = final_messages[offset:]
        last = generated[-1] if generated else None
        if not isinstance(last, AIMessage) or last.tool_calls or not last.text.strip():
            content = "这次任务还没有完成。你可以缩小范围，或补充你最想确认的问题。"
        else:
            content = last.text
        provider = self.graph.llm
        usage = {"llm_calls": 0, "input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
        for message in generated:
            if isinstance(message, AIMessage):
                usage["llm_calls"] += 1
                for key, count in (message.usage_metadata or {}).items():
                    if key in usage:
                        usage[key] += count
        latest = trace[-1] if trace else {}
        return AgentState(
            final_response=content,
            intent=latest.get("tool_name", "general"),
            tool_trace=trace,
            tool_result=latest.get("result"),
            provider=provider.provider_name,
            model=provider.model,
            latency_ms=round((perf_counter() - started) * 1000),
            llm_metrics=usage,
            context=context,
        )
