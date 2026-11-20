import json
import logging
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from app.agent.schemas import PlannerDecision, PlannerSchemaError, parse_planner_decision
from app.agent.skills import skill_prompt
from app.agent.tools.base import ToolArgumentError
from app.agent.tools.registry import ToolRegistry, UnknownToolError
from app.services.life_advice.service import brief_result, brief_trace
from app.services.llm.deepseek import DeepSeekProvider
from app.services.llm.types import LLMMessage

PLANNER_SYSTEM_PROMPT = """你是生活管家 Agent 的工具规划器。
你的职责是判断用户目标，并通过 API 提供的原生工具选择最合适的一个工具。
每次最多调用一个工具；不要自己输出工具调用 JSON。
如果不需要工具，或已有的工具结果足以回答，只输出简短的决策理由。

通用决策原则：
1. 优先理解用户意图，不要做机械关键词匹配。
2. 用户给出自然语言标的时，自动分析标的并调用工具；不要要求用户补证券代码、商品代码或工具名。
3. 对时间敏感、价格、行情、新闻、政策、产品、人物机构、最新事实等问题，
   必须调用工具或 web_search，不要凭模型记忆回答。
4. 专用工具优先于 web_search；专用工具覆盖不了时，再使用 web_search 兜底。
5. 能合理默认时直接默认；只有缺少关键参数且无法安全默认时才 ask_clarification。
6. 只能选择工具清单中存在的工具。
7. arguments 必须严格符合对应工具 schema。
8. 处理“刚才的”“这个”“第二条”等指代时，优先使用会话历史中
   related_entities 提供的真实 ID；存在歧义时必须 ask_clarification。
9. pending_action 表示上一轮正在等待用户补充或确认。当前消息如果是对它的
   回答，必须合并已有参数与当前补充内容，继续原工具；不得重新执行无关旧消息。
10. 用户明确转换话题时忽略 pending_action，按新目标规划。
11. tool_result 非空时表示刚完成一次工具调用。如果已满足用户目标，返回
   final_answer；只有用户目标确实需要下一步时才再返回 call_tool。

工具选择规则：
- 国内天气优先 weather_query。当前气温、湿度、风况用 current；某日天气或是否会下雨用 forecast，
  明天 day_offset=1。结合最近对话解析地点，缺少地点先追问，不根据系统时区猜城市。
  将省份与城市/区县分开传。同名地点让用户选择。境外或超出未来七天的问题使用适合的官方来源。
- 人生避坑建议、指南导览、生活决策与场景答疑优先调用 life_advice（若已注册）。
  只说“人生避坑建议”时用 overview 展示资料导览。以会话历史补全主题，回读条目带章号、条号和版本。
  涉及现行医法财事实，使用官方来源另行核验。
- 旅行、出游、行程、周末去哪、安排几天：调用 travel_plan_create。需要城市；
  日期与天数至少给一个，都没有先追问；不要默认用户所在城市。把“下周五”等相对日期
  按 payload 里的 current_time 归一为 YYYY-MM-DD。
- 修改刚生成的行程（换地点、换顺序、加/减一天）：调用 travel_plan_revise，只传修改要求。
- 市场整体、大盘、A股行情、今天市场怎么样：调用 market_overview，market 默认 A股。
- 个股、指数、ETF 基础行情：调用 market_quote；例如“贵州茅台”“上证指数”“AAPL”。
- 热门板块、热点概念、强势行业：调用 market_hotspots。
- 黄金、金价、白银、原油、油价、铜价等商品价格：调用 commodity_quote，并保留用户原始单位/币种口径。
- 待办、提醒、完成、删除待办：调用对应 todo 工具。
- 改期、延后、提前或修改提醒时间：调用 todo_update。
- 记账、体重、运动、睡眠、喝水、备忘：调用 memo 工具。
- 长期偏好、个人信息、长期习惯、要求你记住或忘掉的信息：调用 memory 工具。
- 科技、AI、人工智能、模型、芯片、机器人相关新闻：调用 news_tech_ai。
- 国际大宗商品、原油、黄金、铜、矿业、能源相关新闻：调用 news_commodities。
- 早报、简报、订阅资讯偏好：调用 briefing_preview。
- 其他需要外部资料的问题，包括最新资料、百科事实、人物机构、产品服务、
  政策规则、教程对比：调用 web_search。

"""

logger = logging.getLogger(__name__)


class PlannerError(RuntimeError):
    pass


class ToolCallingPlanner:
    def __init__(
        self,
        llm: DeepSeekProvider,
        registry: ToolRegistry,
        *,
        max_attempts: int = 3,
    ) -> None:
        self.llm = llm
        self.registry = registry
        self.max_attempts = max_attempts

    async def plan(
        self,
        *,
        message: str,
        context: dict[str, Any],
        tool_result: dict[str, Any] | None = None,
        tool_trace: list[dict[str, Any]] | None = None,
        previous_error: str | None = None,
    ) -> PlannerDecision:
        last_error: Exception | None = None
        aggregate_metrics: dict[str, int | float] = {}
        for _attempt in range(self.max_attempts):
            prompt = self._build_prompt(
                message=message,
                context=context,
                tool_result=tool_result,
                tool_trace=tool_trace or [],
                previous_error=previous_error or (str(last_error) if last_error else None),
            )
            try:
                response = await self.llm.chat(
                    [
                        LLMMessage(
                            role="system",
                            content=PLANNER_SYSTEM_PROMPT + skill_prompt(context),
                        ),
                        LLMMessage(role="user", content=prompt),
                    ],
                    temperature=0,
                    # Reasoning models count hidden reasoning toward this limit, including
                    # the reasoning performed before emitting a native tool call.
                    max_tokens=4096,
                    tools=self.registry.definitions_for_llm(),
                    tool_choice="auto",
                )
                aggregate_metrics = _merge_metrics(
                    aggregate_metrics, response.metrics()
                )
                decision = self._decision_from_response(response)
                self._validate_decision(decision)
                decision.llm_metrics = aggregate_metrics
                return decision
            except PlannerSchemaError as exc:
                # Provider retries happen at the LLM boundary; only malformed plans retry here.
                last_error = exc
                logger.warning(
                    "planner_output_invalid",
                    extra={
                        "attempt": _attempt + 1,
                        "finish_reason": response.finish_reason,
                        "content_length": len(response.content),
                        "error": str(exc),
                    },
                )
        raise PlannerError("planner failed after retries") from last_error

    def _decision_from_response(self, response) -> PlannerDecision:
        tool_calls = getattr(response, "tool_calls", ())
        if tool_calls:
            call = tool_calls[0]
            try:
                arguments = json.loads(call.arguments)
            except json.JSONDecodeError as exc:
                raise PlannerSchemaError(f"invalid tool arguments json: {exc}") from exc
            if not isinstance(arguments, dict):
                raise PlannerSchemaError("tool arguments must be a JSON object")
            return PlannerDecision(
                action="call_tool",
                tool_name=call.name,
                arguments=arguments,
                domain=_domain_for_tool(call.name),
                confidence=1.0,
                reason="模型原生工具调用",
            )

        # Compatibility path for alternate/test providers still returning the old
        # planner JSON contract. DeepSeek native calls take the branch above.
        try:
            return parse_planner_decision(response.content)
        except PlannerSchemaError:
            if response.content.strip():
                return PlannerDecision(
                    action="final_answer",
                    domain="general",
                    confidence=1.0,
                    reason=response.content.strip()[:200],
                )
            raise

    def _validate_decision(self, decision: PlannerDecision) -> None:
        if decision.action != "call_tool":
            return
        if not decision.tool_name:
            raise PlannerSchemaError("tool_name is required")
        try:
            tool = self.registry.get(decision.tool_name)
            tool.validate_arguments(decision.arguments)
        except (UnknownToolError, ToolArgumentError, ValidationError) as exc:
            raise PlannerSchemaError(str(exc)) from exc

    def _build_prompt(
        self,
        *,
        message: str,
        context: dict[str, Any],
        tool_result: dict[str, Any] | None,
        tool_trace: list[dict[str, Any]],
        previous_error: str | None,
    ) -> str:
        payload = {
            "current_time": datetime.now(ZoneInfo("Asia/Shanghai")).strftime(
                "%Y-%m-%d %H:%M %A"
            ),
            "user_message": message,
            "memories": context.get("memories") or [],
            "conversation_history": _bounded_history(
                context.get("conversation_history") or []
            ),
            "pending_action": context.get("pending_action"),
            "tool_result": brief_result(tool_result),
            "tool_trace": brief_trace(tool_trace),
            "tools": self.registry.descriptions_for_prompt(),
            "previous_error": previous_error,
        }
        return json.dumps(payload, ensure_ascii=False)


def _bounded_history(
    history: list[dict[str, Any]], *, character_budget: int = 12000
) -> list[dict[str, Any]]:
    selected: list[dict[str, Any]] = []
    remaining = character_budget
    for item in reversed(history):
        content = str(item.get("content") or "")
        if not content:
            continue
        if len(content) > remaining and selected:
            break
        content = content[-remaining:]
        selected.append(
            {
                "role": item.get("role"),
                "content": content,
                "related_entities": item.get("related_entities") or [],
            }
        )
        remaining -= len(content)
        if remaining <= 0:
            break
    selected.reverse()
    return selected


def _merge_metrics(
    *items: dict[str, int | float],
) -> dict[str, int | float]:
    keys = {
        "llm_calls",
        "llm_latency_ms",
        "input_tokens",
        "output_tokens",
        "total_tokens",
        "estimated_cost_usd",
    }
    return {key: sum(item.get(key, 0) for item in items) for key in keys}


def _domain_for_tool(tool_name: str) -> str:
    return tool_name.split("_", 1)[0] if tool_name else "unknown"
