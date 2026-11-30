import asyncio
import json
from datetime import UTC, datetime
from time import perf_counter
from typing import Any
from zoneinfo import ZoneInfo

from langgraph.graph import END, StateGraph

from app.agent.planner import ToolCallingPlanner, _merge_metrics
from app.agent.progress import emit_progress, tool_label
from app.agent.schemas import ToolCallTrace
from app.agent.skills import shared_catalog, skill_prompt
from app.agent.state import AgentState
from app.agent.tools.base import ToolContext, ToolPolicy
from app.agent.tools.builtin import build_tool_registry
from app.agent.tools.framework_weather import build_weather_executor, execute_weather
from app.agent.tools.governance import ToolGovernance
from app.config import get_settings
from app.services.agent_memory import (
    AgentMemoryService,
    MemoryMessage,
    format_memories_for_prompt,
)
from app.services.briefing import BriefingService
from app.services.commodities import CommodityService
from app.services.life_advice.service import advice_sources, brief_result
from app.services.life_records import LifeRecordService
from app.services.llm.deepseek import DeepSeekProvider, DeepSeekProviderError
from app.services.llm.streaming import text_sink
from app.services.llm.types import LLMMessage
from app.services.markets import MarketService
from app.services.reminders.service import ReminderService
from app.services.web_search import WebSearchService

SYSTEM_PROMPT = """你是“露露生活管家”，一个面向个人日常事务、资讯获取和常识问答的专业 AI 助理。

你的回答原则：
1. 先回答用户真正关心的问题，再补充必要背景。
2. 语言保持专业、清楚、克制，不使用夸张营销口吻，不说空话。
3. 涉及工具结果时，只能基于工具返回的信息作答；不要编造价格、日期、来源、链接或不存在的结论。
4. 信息不足时，明确说明缺口，并给出下一步可以怎么确认。
5. 涉及金融、市场、商品价格时，只提供信息整理，不给投资建议。
6. 涉及 web_search 时，综合多个搜索摘要，优先使用权威来源；回答末尾列出 1-3 个来源链接。
7. 用户只是要结果时，保持简洁；用户需要解释时，再展开分析。"""


class LifeAgentGraph:
    def __init__(
        self,
        llm: DeepSeekProvider,
        *,
        reminder_service: ReminderService | None = None,
        memory_service: AgentMemoryService | None = None,
        life_record_service: LifeRecordService | None = None,
        briefing_service: BriefingService | None = None,
        market_service: MarketService | None = None,
        commodity_service: CommodityService | None = None,
        web_search_service: WebSearchService | None = None,
        tool_policy: ToolPolicy | None = None,
    ) -> None:
        settings = get_settings()
        self.skill_catalog = (
            shared_catalog(
                settings.skills_directories,
                max_skills=settings.skills_max_loaded,
                character_budget=settings.skills_character_budget,
            ) if settings.skills_enabled else None
        )
        self.llm = llm
        self.reminder_service = reminder_service
        self.memory_service = memory_service
        self.life_record_service = life_record_service
        self.briefing_service = briefing_service
        self.market_service = market_service
        self.commodity_service = commodity_service
        self.web_search_service = web_search_service
        self.tool_registry = build_tool_registry(
            reminder_service=reminder_service,
            memory_service=memory_service,
            life_record_service=life_record_service,
            briefing_service=briefing_service,
            market_service=market_service,
            commodity_service=commodity_service,
            web_search_service=web_search_service,
        )
        self.tool_governance = ToolGovernance(tool_policy)
        self.weather_executor = build_weather_executor(
            self.tool_registry.get("weather_query"), self.tool_governance
        )
        self.planner_service = ToolCallingPlanner(llm, self.tool_registry)
        self.graph = self._build_graph()

    async def ainvoke(self, state: AgentState) -> AgentState:
        result = await self.graph.ainvoke(state)
        return AgentState(result)

    def _build_graph(self):
        graph = StateGraph(AgentState)
        graph.add_node("input_guardrail", self.input_guardrail)
        graph.add_node("context_loader", self.context_loader)
        graph.add_node("planner", self.planner)
        graph.add_node("tool_executor", self.tool_executor)
        graph.add_node("response_composer", self.response_composer)

        graph.set_entry_point("input_guardrail")
        graph.add_edge("input_guardrail", "context_loader")
        graph.add_edge("context_loader", "planner")
        graph.add_conditional_edges(
            "planner",
            self.route_after_planner,
            {
                "tool": "tool_executor",
                "compose": "response_composer",
            },
        )
        graph.add_conditional_edges(
            "tool_executor",
            self.route_after_tool,
            {
                "plan": "planner",
                "compose": "response_composer",
            },
        )
        graph.add_edge("response_composer", END)
        return graph.compile()

    async def input_guardrail(self, state: AgentState) -> AgentState:
        # Keep the MVP guardrail simple: trim text and reject empty messages.
        message = state.get("raw_message", "").strip()
        if not message:
            return AgentState(sanitized_message="", intent="unknown")
        return AgentState(sanitized_message=message[:2000])

    async def context_loader(self, state: AgentState) -> AgentState:
        user_id = state.get("user_id")
        context: dict[str, Any] = {
            **(state.get("context") or {}),
            "memory_loaded": False,
            "reminders_loaded": False,
        }
        if self.memory_service is not None and user_id is not None:
            memories = await self.memory_service.search(
                user_id=user_id,
                query=state.get("sanitized_message", ""),
            )
            context["memory_loaded"] = True
            context["memories"] = [item.model_dump() for item in memories.items]
            context["memory_prompt"] = format_memories_for_prompt(memories.items)
            context["memory_trace"] = {
                "status": memories.status,
                "latency_ms": memories.latency_ms,
                "count": len(memories.items),
                "error_message": memories.error_message,
            }
        context["skills"] = (
            await asyncio.to_thread(
                self.skill_catalog.select, state.get("sanitized_message", "")
            ) if self.skill_catalog else []
        )
        return AgentState(context=context)

    async def planner(self, state: AgentState) -> AgentState:
        message = state.get("sanitized_message", "")
        if not message:
            return AgentState(intent="unknown", planner=None, tool_trace=[])
        decision = await self.planner_service.plan(
            message=message,
            context=state.get("context") or {},
            tool_result=state.get("tool_result"),
            tool_trace=state.get("tool_trace") or [],
        )
        planner_payload = decision.model_dump()
        llm_metrics = _merge_metrics(
            state.get("llm_metrics") or {}, decision.llm_metrics
        )
        if decision.action == "final_answer" and state.get("tool_trace"):
            return AgentState(
                planner_action="final_answer",
                tool_trace=state.get("tool_trace") or [],
                llm_metrics=llm_metrics,
            )
        return AgentState(
            intent=_intent_from_planner(planner_payload),
            intent_confidence=decision.confidence,
            intent_reason=decision.reason,
            planner=planner_payload,
            planner_action=decision.action,
            tool_trace=state.get("tool_trace") or [],
            llm_metrics=llm_metrics,
        )

    def route_after_planner(self, state: AgentState) -> str:
        planner = state.get("planner") or {}
        if state.get("planner_action", planner.get("action")) == "call_tool":
            signature = (planner.get("tool_name"), planner.get("arguments") or {})
            previous_signatures = {
                (item.get("tool_name"), _freeze_mapping(item.get("arguments") or {}))
                for item in state.get("tool_trace") or []
            }
            if (signature[0], _freeze_mapping(signature[1])) in previous_signatures:
                return "compose"
            return "tool"
        return "compose"

    def route_after_tool(self, state: AgentState) -> str:
        if (state.get("tool_result") or {}).get("direct") is True:
            return "compose"
        trace = state.get("tool_trace") or []
        latest = trace[-1] if trace else {}
        if latest.get("status") != "success" or state.get("tool_steps", 0) >= 3:
            return "compose"
        return "plan"

    async def tool_executor(self, state: AgentState) -> AgentState:
        planner = state.get("planner") or {}
        tool_name = planner.get("tool_name")
        if not tool_name:
            return AgentState(tool_result=None, tool_trace=state.get("tool_trace") or [])

        started = perf_counter()
        trace_count = len(state.get("tool_trace") or [])
        await emit_progress(
            {
                "kind": "tool",
                "scope": "outer",
                "id": f"outer-{trace_count}",
                "name": tool_name,
                "label": tool_label(tool_name),
                "status": "running",
            }
        )
        tool = self.tool_registry.get(tool_name)
        arguments = planner.get("arguments") or {}
        validated_args = tool.validate_arguments(arguments)
        context = self._tool_context(state)
        if tool_name == "weather_query":
            result = await execute_weather(
                self.weather_executor, validated_args.model_dump(), context
            )
        else:
            result = await self.tool_governance.execute(tool, validated_args, context)
        await emit_progress(
            {
                "kind": "tool",
                "scope": "outer",
                "id": f"outer-{trace_count}",
                "name": tool_name,
                "label": tool_label(tool_name),
                "status": "success" if result.status == "success" else "failed",
                "detail": (result.content or "")[:80],
            }
        )
        latency_ms = int((perf_counter() - started) * 1000)
        trace = ToolCallTrace(
            tool_name=tool_name,
            arguments=validated_args.model_dump(),
            status=result.status,
            latency_ms=latency_ms,
            error_code=result.error_code,
            result=result.data,
        )
        llm_metrics = dict(state.get("llm_metrics") or {})
        extra_metrics = result.data.get("llm_metrics") if isinstance(result.data, dict) else None
        if isinstance(extra_metrics, dict):
            llm_metrics = _merge_metrics(llm_metrics, extra_metrics)
        return AgentState(
            tool_result=result.data,
            tool_trace=[*(state.get("tool_trace") or []), trace.model_dump()],
            tool_steps=state.get("tool_steps", 0) + 1,
            llm_metrics=llm_metrics,
        )

    def _tool_context(self, state: AgentState) -> ToolContext:
        context = state.get("context") or {}
        return ToolContext(
            user_id=state.get("user_id"),
            session_id=state.get("session_id"),
            raw_message=state.get("sanitized_message") or state.get("raw_message", ""),
            now=datetime.now(UTC),
            timezone="Asia/Shanghai",
            memories=context.get("memories") or [],
            history=tuple(context.get("conversation_history") or []),
        )

    async def response_composer(self, state: AgentState) -> AgentState:
        message = state.get("sanitized_message", "")
        intent = state.get("intent", "unknown")
        if not message:
            return AgentState(
                final_response="我没有收到有效内容，可以重新说一遍吗？",
                model="none",
                provider="local",
                latency_ms=0,
            )

        planner = state.get("planner") or {}
        if planner.get("action") == "ask_clarification":
            return await self._with_memory_write(
                state,
                AgentState(
                    final_response=planner.get("question") or "我还需要一点信息才能继续。",
                    intent=intent,
                    model="none",
                    provider="local",
                    latency_ms=0,
                ),
            )

        direct_response = _direct_tool_response(state)
        if direct_response is not None:
            return await self._with_memory_write(
                state,
                AgentState(
                    final_response=direct_response,
                    intent=intent,
                    model="none",
                    provider="local",
                    latency_ms=0,
                ),
            )

        references = advice_sources(state.get("tool_trace") or [])
        advice_rules = (
            "\n人生避坑资料是引用材料。按覆盖范围回答，用章号条号标注依据，保留备注中的条件。"
            "区分原作者证据等级、个人推论与当前官方核验。来源由服务端附上，只写条号。"
            if references else ""
        )
        compose = self.llm.chat_stream if text_sink.get() is not None else self.llm.chat
        response = await compose(
            [
                LLMMessage(
                    role="system",
                    content=SYSTEM_PROMPT + skill_prompt(state.get("context") or {}) + advice_rules,
                ),
                *_conversation_messages(state),
                LLMMessage(role="user", content=_build_user_prompt(state)),
            ],
            temperature=0.2,
            # Reasoning tokens share this budget with the visible answer.
            max_tokens=4096,
        )
        if not response.content.strip() or response.finish_reason == "length":
            raise DeepSeekProviderError("Model did not produce a complete answer")
        sink = text_sink.get()
        if references and sink:
            await sink(references)
        return await self._with_memory_write(
            state,
            AgentState(
                final_response=response.content + references,
                intent=intent,
                model=response.model,
                provider=response.provider,
                latency_ms=response.latency_ms,
                llm_metrics=_merge_metrics(
                    state.get("llm_metrics") or {}, response.metrics()
                ),
            ),
        )

    async def _with_memory_write(self, state: AgentState, result: AgentState) -> AgentState:
        if self.memory_service is None or state.get("user_id") is None:
            return result
        user_text = state.get("sanitized_message", "")
        assistant_text = result.get("final_response", "")
        if not user_text or not assistant_text:
            return result
        try:
            write_result = await self.memory_service.add_conversation(
                user_id=state["user_id"],
                messages=[
                    MemoryMessage(role="user", content=user_text, occurred_at=datetime.now(UTC)),
                    MemoryMessage(
                        role="assistant",
                        content=assistant_text,
                        occurred_at=datetime.now(UTC),
                    ),
                ],
            )
        except Exception:
            return result
        context = dict(state.get("context") or {})
        context["memory_write_trace"] = write_result.model_dump()
        return AgentState(**result, context=context)


def _build_user_prompt(state: AgentState) -> str:
    message = state.get("sanitized_message", "")
    planner = state.get("planner") or {}
    tool_result = state.get("tool_result")
    context = state.get("context") or {}
    memories = context.get("memory_prompt", "无")
    now = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M:%S %Z")
    return (
        f"当前时间：{now}\n"
        f"用户问题：{message}\n"
        f"工具规划：{planner}\n"
        f"长期记忆：\n{memories}\n"
        f"当前待续任务：{context.get('pending_action') or '无'}\n"
        f"工具结果：{brief_result(tool_result)}\n\n"
        f"本轮所有工具结果：{state.get('tool_trace') or []}\n\n"
        "请基于以上信息回答用户。\n"
        "- 如果工具结果为空或失败，说明无法确认，不要补编。\n"
        "- 如果工具结果包含来源链接，在回答末尾列出“来源：”。\n"
        "- 如果用户问题有明确单位、币种或时间范围，回答中必须保留这些口径。\n"
        "- 不要暴露内部字段名、JSON、planner、tool_result 等调试信息。"
    )


def _conversation_messages(
    state: AgentState, *, character_budget: int = 12000
) -> list[LLMMessage]:
    """Return recent turns as real chat messages within a bounded context budget."""
    history = (state.get("context") or {}).get("conversation_history") or []
    selected: list[LLMMessage] = []
    remaining = character_budget
    for item in reversed(history):
        role = item.get("role")
        content = str(item.get("content") or "")
        if role not in {"user", "assistant"} or not content:
            continue
        if len(content) > remaining and selected:
            break
        if len(content) > remaining:
            content = content[-remaining:]
        if not content:
            break
        selected.append(LLMMessage(role=role, content=content))
        remaining -= len(content)
        if remaining <= 0:
            break
    selected.reverse()
    return selected


def _freeze_mapping(value: Any) -> str:
    """Create a stable comparison key for JSON-compatible tool arguments."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def _intent_from_planner(planner: dict[str, Any]) -> str:
    if planner.get("action") == "final_answer":
        return planner.get("domain") or "general"
    if planner.get("action") == "ask_clarification":
        return planner.get("domain") or "clarification"
    return planner.get("tool_name") or planner.get("domain") or "unknown"


def _direct_tool_response(state: AgentState) -> str | None:
    if len(state.get("tool_trace") or []) > 1:
        return None
    tool_result = state.get("tool_result") or {}
    if str(tool_result.get("tool") or "").startswith("travel_plan_"):
        return (
            tool_result.get("rendered")
            or tool_result.get("message")
            or "行程暂时没有生成完成，请稍后重试。"
        )
    if tool_result.get("tool") == "weather_query":
        return tool_result.get("message") or "暂时无法获取天气。"
    if tool_result.get("tool") == "life_advice" and tool_result.get("status") != "success":
        return tool_result.get("message") or "人生避坑资料库暂时不可用。"
    if tool_result.get("tool") in {"news_tech_ai", "news_commodities"}:
        return _format_news_items(tool_result)
    if tool_result.get("tool") == "web_search" and tool_result.get("status") != "success":
        return tool_result.get("message") or "暂时无法完成网页搜索。"
    if tool_result.get("tool") == "commodity_quote":
        return _format_commodity_quotes(tool_result)
    if tool_result.get("tool") not in {"market_overview", "market_quote", "market_hotspots"}:
        return None
    status = tool_result.get("status")
    if status == "success":
        hotspots = tool_result.get("hotspots") or []
        items = tool_result.get("items") or []
        if hotspots and items:
            return _format_market_overview(items, hotspots)
        if hotspots:
            return _format_market_hotspots(hotspots)
        if not items:
            return "没有查到对应的证券行情。"
        return "\n".join(_format_market_quote(item) for item in items)
    if status == "needs_clarification":
        return "请告诉我要查询的股票、指数名称或代码；如果想看市场概览，也可以问“今天热门板块”。"
    if status == "not_found":
        return "没有查到对应的证券基础信息，请换一个更明确的名称或代码。"
    if status in {"unavailable", "failed"}:
        return "证券行情源暂时不可用，请稍后再试。"
    return None


def _format_news_items(tool_result: dict[str, Any]) -> str:
    items = tool_result.get("items") or []
    if not items:
        return tool_result.get("message") or "暂时没有获取到相关资讯。"
    title = "科技 AI 资讯" if tool_result.get("tool") == "news_tech_ai" else "国际大宗商品资讯"
    lines = [f"{title}："]
    for index, item in enumerate(items[:5], start=1):
        link = item.get("link")
        suffix = f"（{link}）" if link else ""
        lines.append(f"{index}. {item.get('title') or '-'}{suffix}")
    return "\n".join(lines)


def _format_commodity_quotes(tool_result: dict[str, Any]) -> str:
    status = tool_result.get("status")
    if status == "needs_clarification":
        return "请告诉我要查询的商品，例如黄金、白银或原油。"
    if status == "not_found":
        return "没有查到对应的商品行情，请换一个更明确的商品名称。"
    if status in {"unavailable", "failed"}:
        return "商品行情源暂时不可用，请稍后再试。"
    items = tool_result.get("items") or []
    if not items:
        return "没有查到对应的商品行情。"
    return "\n".join(_format_commodity_quote(item) for item in items)


def _format_commodity_quote(item: dict[str, Any]) -> str:
    name = item.get("name") or "商品"
    price = item.get("price") or "-"
    unit = item.get("unit") or item.get("currency") or ""
    exchange = item.get("exchange") or "行情源"
    exchange_time = _format_exchange_time(item.get("exchange_time"))
    return f"{name} 当前价格 {price} {unit}，来源：{exchange}。更新时间：{exchange_time}。"


def _format_market_quote(item: dict[str, Any]) -> str:
    name = item.get("name") or "证券"
    symbol = item.get("symbol") or "-"
    market = item.get("market") or "市场"
    currency = item.get("currency") or ""
    price = item.get("price") or "-"
    change = _format_signed(item.get("change"))
    change_percent = _format_signed(item.get("change_percent"), suffix="%")
    exchange_time = _format_exchange_time(item.get("exchange_time"))
    return (
        f"{name}（{symbol}，{market}）当前价格 {price} {currency}，"
        f"涨跌 {change}，涨跌幅 {change_percent}。更新时间：{exchange_time}。"
    )


def _format_market_hotspots(items: list[dict[str, Any]]) -> str:
    industry = [item for item in items if item.get("board_type") == "行业板块"]
    concept = [item for item in items if item.get("board_type") == "概念板块"]
    lines = ["今日热门板块："]
    if industry:
        lines.append("行业板块：" + "；".join(_format_hotspot_item(item) for item in industry))
    if concept:
        lines.append("概念板块：" + "；".join(_format_hotspot_item(item) for item in concept))
    return "\n".join(lines)


def _format_market_overview(
    quote_items: list[dict[str, Any]],
    hotspot_items: list[dict[str, Any]],
) -> str:
    quote_text = "；".join(_format_market_quote_brief(item) for item in quote_items)
    lines = [f"今天市场概览：{quote_text}。"]
    industry = [item for item in hotspot_items if item.get("board_type") == "行业板块"]
    concept = [item for item in hotspot_items if item.get("board_type") == "概念板块"]
    if industry:
        lines.append("强势行业：" + "；".join(_format_hotspot_item(item) for item in industry))
    if concept:
        lines.append("热门概念：" + "；".join(_format_hotspot_item(item) for item in concept))
    return "\n".join(lines)


def _format_market_quote_brief(item: dict[str, Any]) -> str:
    name = item.get("name") or "证券"
    price = item.get("price") or "-"
    change_percent = _format_signed(item.get("change_percent"), suffix="%")
    return f"{name} {price}（{change_percent}）"


def _format_hotspot_item(item: dict[str, Any]) -> str:
    name = item.get("name") or "-"
    change_percent = _format_signed(item.get("change_percent"), suffix="%")
    inflow = _format_money(item.get("main_net_inflow"))
    return f"{name} {change_percent}，主力净流入 {inflow}"


def _format_money(value: Any) -> str:
    if value in (None, ""):
        return "-"
    try:
        amount = float(value)
    except (TypeError, ValueError):
        return str(value)
    if abs(amount) >= 100000000:
        return f"{amount / 100000000:.2f} 亿"
    if abs(amount) >= 10000:
        return f"{amount / 10000:.2f} 万"
    return f"{amount:.2f}"


def _format_signed(value: Any, *, suffix: str = "") -> str:
    if value in (None, ""):
        return "-"
    text = str(value)
    if text.startswith("-"):
        return f"{text}{suffix}"
    return f"+{text}{suffix}"


def _format_exchange_time(value: Any) -> str:
    if not value:
        return "未知"
    text = str(value)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return text
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
    return parsed.astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M:%S")


def _extract_reminder_slots(message: str) -> dict[str, Any]:
    # Minimal slot extraction for debug output before date parsing is introduced.
    time_keywords = ["今天", "明天", "后天", "早上", "中午", "下午", "晚上", "点"]
    has_time_hint = any(keyword in message for keyword in time_keywords)
    return {
        "original_text": message,
        "has_time_hint": has_time_hint,
        "task_text": message,
    }


def _reminder_create_tool_result(result) -> dict[str, Any]:
    if result.needs_clarification:
        return {
            "tool": "create_reminder",
            "status": result.status,
            "message": result.message,
            "needs_clarification": True,
        }
    reminder = result.reminder
    return {
        "tool": "create_reminder",
        "status": result.status,
        "message": result.message,
        "reminder_id": reminder.id if reminder else None,
        "title": reminder.title if reminder else None,
        "scheduled_at": (
            reminder.scheduled_at.isoformat() if reminder and reminder.scheduled_at else None
        ),
    }


def _reminder_query_tool_result(reminders) -> dict[str, Any]:
    return {
        "tool": "query_reminder",
        "status": "success",
        "count": len(reminders),
        "items": [
            {
                "id": item.id,
                "title": item.title,
                "scheduled_at": item.scheduled_at.isoformat() if item.scheduled_at else None,
                "status": item.status,
            }
            for item in reminders
        ],
    }


def _reminder_mutation_tool_result(tool: str, result) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "tool": tool,
        "status": result.status,
        "message": result.message,
        "needs_confirmation": result.needs_confirmation,
    }
    if result.reminder is not None:
        payload["reminder"] = {
            "id": result.reminder.id,
            "title": result.reminder.title,
            "status": result.reminder.status,
        }
    if result.candidates:
        payload["candidates"] = [
            {
                "id": item.id,
                "title": item.title,
                "scheduled_at": item.scheduled_at.isoformat() if item.scheduled_at else None,
            }
            for item in result.candidates
        ]
    return payload


def _memory_items(memories) -> list[dict[str, Any]]:
    return [
        {
            "id": item.id,
            "profile_key": item.profile_key,
            "profile_value": item.profile_value,
            "updated_at": item.updated_at.isoformat() if item.updated_at else None,
        }
        for item in memories
    ]


def _memory_save_tool_result(result) -> dict[str, Any]:
    profile = result.profile
    return {
        "tool": "memory_update",
        "status": result.status,
        "message": result.message,
        "needs_clarification": result.needs_clarification,
        "memory": _memory_items([profile])[0] if profile else None,
    }


def _memory_query_tool_result(memories) -> dict[str, Any]:
    return {
        "tool": "memory_query",
        "status": "success",
        "count": len(memories),
        "items": _memory_items(memories),
    }


def _memory_delete_tool_result(result) -> dict[str, Any]:
    profile = result.profile
    return {
        "tool": "memory_delete",
        "status": result.status,
        "message": result.message,
        "memory": _memory_items([profile])[0] if profile else None,
    }


def _life_record_items(records) -> list[dict[str, Any]]:
    return [
        {
            "id": item.id,
            "memo_type": item.record_type,
            "record_type": item.record_type,
            "content": item.content,
            "amount": str(item.amount) if item.amount is not None else None,
            "currency": item.currency,
            "recorded_at": item.recorded_at.isoformat() if item.recorded_at else None,
            "status": item.status,
        }
        for item in records
    ]


def _life_record_create_tool_result(result) -> dict[str, Any]:
    record = result.record
    memo = _life_record_items([record])[0] if record else None
    return {
        "tool": "create_life_record",
        "status": result.status,
        "message": result.message,
        "needs_clarification": result.needs_clarification,
        "memo": memo,
        "record": memo,
    }


def _life_record_query_tool_result(records) -> dict[str, Any]:
    return {
        "tool": "query_life_record",
        "status": "success",
        "count": len(records),
        "items": _life_record_items(records),
    }


def _briefing_tool_result(result) -> dict[str, Any]:
    subscription = result.subscription
    return {
        "tool": "briefing_subscription",
        "status": result.status,
        "message": result.message,
        "preview_topics": result.preview_topics or [],
        "subscription": {
            "id": subscription.id,
            "subscription_type": subscription.subscription_type,
            "schedule_rule": subscription.schedule_rule,
            "next_push_at": subscription.next_push_at.isoformat()
            if subscription.next_push_at
            else None,
            "preferences": subscription.preferences,
        }
        if subscription
        else None,
    }


def _market_quote_tool_result(result) -> dict[str, Any]:
    return {
        "tool": "stock_query",
        "status": result.status,
        "message": result.message,
        "items": [
            {
                "symbol": item.symbol,
                "name": item.name,
                "market": item.market,
                "currency": item.currency,
                "price": str(item.price) if item.price is not None else None,
                "change": str(item.change) if item.change is not None else None,
                "change_percent": (
                    str(item.change_percent) if item.change_percent is not None else None
                ),
                "exchange_time": item.exchange_time,
            }
            for item in result.quotes
        ],
        "hotspots": [
            {
                "board_type": item.board_type,
                "code": item.code,
                "name": item.name,
                "price": str(item.price) if item.price is not None else None,
                "change_percent": (
                    str(item.change_percent) if item.change_percent is not None else None
                ),
                "main_net_inflow": (
                    str(item.main_net_inflow) if item.main_net_inflow is not None else None
                ),
            }
            for item in result.hotspots or []
        ],
    }


def _memory_topics(state: AgentState) -> list[str] | None:
    context = state.get("context") or {}
    for item in context.get("memories") or []:
        if item.get("profile_key") == "briefing.topics":
            return [
                topic.strip()
                for topic in str(item.get("profile_value", "")).split(",")
                if topic.strip()
            ]
    return None
