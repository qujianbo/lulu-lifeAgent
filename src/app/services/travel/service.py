"""Travel planning orchestration: sub-agent streaming, progress and results."""

import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from time import perf_counter
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import BaseTool

from app.agent.progress import emit_progress, tool_label
from app.agent.tools.base import ToolContext
from app.config import Settings
from app.services.travel.agent import build_travel_agent
from app.services.travel.schemas import TravelConstraints, TravelResult
from app.services.travel.tools import build_travel_tools

logger = logging.getLogger(__name__)

AgentFactory = Callable[[list[BaseTool]], Any]


@dataclass
class StepState:
    todos: list[dict] = field(default_factory=list)
    tools: dict[str, dict] = field(default_factory=dict)
    final: dict | None = None
    errors: list[str] = field(default_factory=list)
    ai_messages: list[AIMessage] = field(default_factory=list)
    tool_calls: int = 0


class TravelService:
    def __init__(self, settings: Settings, *, agent_factory: AgentFactory | None = None) -> None:
        self.settings = settings
        self.agent_factory = agent_factory

    async def run(
        self,
        *,
        ctx: ToolContext,
        constraints: TravelConstraints | None,
        mode: str = "create",
        previous_plan: str | None = None,
        instruction: str | None = None,
    ) -> TravelResult:
        if not self.settings.travel_enabled:
            return TravelResult(status="failed", message="旅行规划功能未启用。")
        started = perf_counter()
        tools = build_travel_tools(settings=self.settings, ctx=ctx)
        try:
            agent = (
                self.agent_factory(tools)
                if self.agent_factory is not None
                else build_travel_agent(self.settings, tools)
            )
            goal = _build_goal(
                ctx=ctx,
                constraints=constraints,
                mode=mode,
                previous_plan=previous_plan,
                instruction=instruction,
            )
            state = StepState()
            async for update in agent.astream(
                {"messages": [HumanMessage(content=goal)]},
                stream_mode="updates",
                config={"recursion_limit": 30},
            ):
                if not isinstance(update, dict):
                    continue
                for event in consume_update(update, state):
                    await emit_progress(event)
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            logger.warning("travel_plan_timeout")
            return TravelResult(status="failed", message="规划超时，请稍后重试。")
        except Exception:
            logger.exception("travel_plan_failed")
            return TravelResult(
                status="failed",
                message="旅行规划暂时不可用，请稍后再试。",
            )

        if state.final is None:
            detail = state.errors[0] if state.errors else "没有生成最终方案"
            return TravelResult(
                status="failed",
                message=f"行程没有完成（{detail}），请重试或换一种说法。",
                warnings=state.errors[:3],
                progress_summary=_progress_summary(state, started),
            )

        rendered = str(state.final.get("rendered") or "")
        rendered = _truncate(rendered, self.settings.travel_max_plan_chars)
        warnings = [str(item) for item in state.final.get("warnings") or []]
        return TravelResult(
            status="updated" if mode == "revise" else "created",
            message="已按你的要求重做，上一版不再保留。" if mode == "revise" else "行程已生成。",
            rendered=rendered,
            summary=str(state.final.get("summary") or ""),
            plan_id=str(state.final.get("plan_id") or ""),
            warnings=warnings,
            progress_summary=_progress_summary(state, started),
            llm_metrics=_metrics(state.ai_messages, self.settings),
        )


def consume_update(update: dict[str, Any], state: StepState) -> list[dict[str, Any]]:
    """Translate one graph update into user-visible progress events."""
    events: list[dict[str, Any]] = []
    for _node, patch in update.items():
        if not isinstance(patch, dict):
            continue
        todos = patch.get("todos")
        if todos is not None:
            state.todos = list(todos)
            events.append({"kind": "todos", "scope": "travel", "todos": state.todos})
        for message in patch.get("messages") or []:
            if isinstance(message, AIMessage):
                state.ai_messages.append(message)
                for call in message.tool_calls or []:
                    name = str(call.get("name") or "tool")
                    call_id = str(call.get("id") or "")
                    state.tools[call_id] = {
                        "name": name,
                        "label": tool_label(name),
                        "status": "running",
                    }
                    if name == "write_todos":
                        continue
                    state.tool_calls += 1
                    events.append(_tool_event(call_id, state.tools[call_id]))
            elif isinstance(message, ToolMessage):
                known = state.tools.get(message.tool_call_id, {})
                name = str(message.name or known.get("name", "tool"))
                status = "failed" if message.status == "error" else "success"
                entry = state.tools.setdefault(
                    message.tool_call_id, {"name": name, "label": tool_label(name)}
                )
                entry.update({"status": status, "detail": _brief(message.content)})
                if name == "write_todos":
                    continue
                events.append(_tool_event(message.tool_call_id, entry))
                if name == "finalize_itinerary" and status == "success":
                    payload = _json_object(message.content)
                    if payload is None:
                        state.errors = ["最终方案格式不可解析"]
                    elif payload.get("ok"):
                        state.final = payload
                    else:
                        state.errors = [str(item) for item in payload.get("errors") or []]
                        events.append(
                            {
                                "kind": "notice",
                                "scope": "travel",
                                "message": f"校验发现 {len(state.errors)} 处问题，正在调整",
                            }
                        )
    return events


def _tool_event(call_id: str, entry: dict) -> dict[str, Any]:
    event = {
        "kind": "tool",
        "scope": "travel",
        "id": call_id,
        "name": entry.get("name"),
        "label": entry.get("label"),
        "status": entry.get("status"),
    }
    if entry.get("detail"):
        event["detail"] = entry["detail"]
    return event


def _build_goal(
    *,
    ctx: ToolContext,
    constraints: TravelConstraints,
    mode: str,
    previous_plan: str | None,
    instruction: str | None,
) -> str:
    lines = [f"当前时间：{ctx.now:%Y-%m-%d %H:%M}（{ctx.timezone}）"]
    if constraints is not None:
        end_date = constraints.start_date + timedelta(days=constraints.days - 1)
        lines.extend(
            [
                f"目的地：{constraints.destination}",
                f"出发日期：{constraints.start_date.isoformat()}",
                f"行程：{constraints.days} 天（至 {end_date.isoformat()}）",
                f"人数：{constraints.travelers}",
                f"节奏：{constraints.pace}",
            ]
        )
        if constraints.origin:
            lines.append(f"出发地：{constraints.origin}")
        if constraints.budget_cny:
            lines.append(f"总预算：{constraints.budget_cny} 元")
        if constraints.interests:
            lines.append(f"兴趣：{'、'.join(constraints.interests)}")
    if ctx.raw_message:
        lines.append(f"用户原话：{ctx.raw_message[:500]}")
    if mode == "revise" and previous_plan:
        lines.extend(
            [
                "",
                "上一版行程如下（用户已看过）：",
                previous_plan[:6000],
                "",
                f"本次修改要求：{instruction or '按新要求调整'}",
                "只改需要改的部分，其余内容尽量保持不变；改完必须重新调用 finalize_itinerary。",
            ]
        )
    else:
        lines.extend(["", "请按系统规则完成规划，最后调用 finalize_itinerary。"])
    return "\n".join(lines)


def _progress_summary(state: StepState, started: float) -> dict[str, Any]:
    labels: list[str] = []
    for entry in state.tools.values():
        if entry.get("name") == "write_todos":
            continue
        label = str(entry.get("label") or entry.get("name"))
        if label not in labels:
            labels.append(label)
    return {
        "steps": len(state.todos),
        "tools": labels,
        "tool_calls": state.tool_calls,
        "elapsed_ms": round((perf_counter() - started) * 1000),
    }


def _metrics(messages: list[AIMessage], settings: Settings) -> dict[str, int | float]:
    input_tokens = output_tokens = total_tokens = 0
    for message in messages:
        usage = message.usage_metadata or {}
        input_tokens += int(usage.get("input_tokens") or 0)
        output_tokens += int(usage.get("output_tokens") or 0)
        total_tokens += int(usage.get("total_tokens") or 0)
    cost = (
        input_tokens * settings.deepseek_input_cost_per_million_usd
        + output_tokens * settings.deepseek_output_cost_per_million_usd
    ) / 1_000_000
    return {
        "llm_calls": len(messages),
        "llm_latency_ms": 0,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": total_tokens,
        "estimated_cost_usd": cost,
    }


def _truncate(rendered: str, limit: int) -> str:
    if len(rendered) <= limit:
        return rendered
    head = rendered[: max(0, limit - 80)].rsplit("\n", 1)[0].rstrip()
    return head + "\n\n（方案较长，已截断；可以让我分天展开。）"


def _brief(content: Any) -> str:
    return " ".join(str(content or "").split())[:100]


def _json_object(content: Any) -> dict | None:
    try:
        payload = json.loads(str(content))
    except (TypeError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None
