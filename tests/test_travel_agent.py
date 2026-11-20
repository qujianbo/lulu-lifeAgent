import json
from datetime import UTC, datetime, timedelta

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from app.agent.graph import LifeAgentGraph, _direct_tool_response
from app.agent.planner import PLANNER_SYSTEM_PROMPT, ToolCallingPlanner
from app.agent.progress import progress_sink
from app.agent.tools.base import ToolContext
from app.agent.tools.builtin import build_tool_registry
from app.config import Settings
from app.services.travel.agent import build_travel_agent
from app.services.travel.schemas import TravelConstraints
from app.services.travel.service import TravelService
from app.services.travel.tools import build_travel_tools
from tests.travel_helpers import sample_plan


def _ctx() -> ToolContext:
    return ToolContext(None, None, "杭州三天", datetime.now(UTC), "Asia/Shanghai", [], ())


def test_registry_exposes_travel_tools_when_enabled() -> None:
    registry = build_tool_registry()

    assert registry.has("travel_plan_create")
    assert registry.has("travel_plan_revise")


def test_travel_agent_builds_model_and_tools_loop() -> None:
    settings = Settings(deepseek_api_key="test", travel_enabled=True, travel_max_model_calls=6)
    tools = build_travel_tools(settings=settings, ctx=_ctx())
    model = FakeMessagesListChatModel(responses=[AIMessage(content="ok")])

    agent = build_travel_agent(settings, tools, model=model)

    nodes = set(agent.get_graph().nodes)
    assert {"model", "tools"} <= nodes
    assert any("TodoListMiddleware" in node for node in nodes)


def test_direct_response_returns_rendered_travel_plan() -> None:
    state = {
        "tool_trace": [{"tool_name": "travel_plan_create"}],
        "tool_result": {
            "tool": "travel_plan_create",
            "status": "success",
            "rendered": "### 杭州 3 天",
        },
    }

    assert _direct_tool_response(state) == "### 杭州 3 天"


def test_direct_route_short_circuits_replanning() -> None:
    state = {"tool_result": {"direct": True}, "tool_trace": [], "tool_steps": 1}

    assert LifeAgentGraph.route_after_tool(None, state) == "compose"


def test_planner_prompt_includes_travel_rules_and_current_time() -> None:
    planner = ToolCallingPlanner(None, build_tool_registry())
    payload = json.loads(
        planner._build_prompt(
            message="下周五去杭州",
            context={},
            tool_result=None,
            tool_trace=[],
            previous_error=None,
        )
    )

    assert "current_time" in payload and len(payload["current_time"]) > 10
    assert "travel_plan_create" in PLANNER_SYSTEM_PROMPT
    assert "travel_plan_revise" in PLANNER_SYSTEM_PROMPT


class ScriptedModel(BaseChatModel):
    responses: list

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        return ChatResult(generations=[ChatGeneration(message=self.responses.pop(0))])


async def test_real_agent_loop_runs_tools_and_finalizes() -> None:
    settings = Settings(deepseek_api_key="test", travel_enabled=True, travel_max_model_calls=8)
    plan = sample_plan()
    model = ScriptedModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "t1",
                        "name": "write_todos",
                        "args": {"todos": [{"content": "排行程", "status": "in_progress"}]},
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "t2",
                        "name": "validate_itinerary",
                        "args": {"plan": plan},
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "t3",
                        "name": "finalize_itinerary",
                        "args": {"plan": plan},
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="完成"),
        ]
    )
    start = (datetime.now(UTC) + timedelta(days=1)).date()
    constraints = TravelConstraints(destination="杭州", start_date=start, days=3, travelers=2)
    service = TravelService(
        settings,
        agent_factory=lambda tools: build_travel_agent(settings, tools, model=model),
    )

    result = await service.run(ctx=_ctx(), constraints=constraints)

    assert result.status == "created"
    assert result.plan_id.startswith("tp_")
    assert "Day 1" in result.rendered
    assert result.progress_summary["steps"] == 1
    assert progress_sink.get() is None


class TravelFakeLLM:
    def __init__(self) -> None:
        self.calls = 0

    async def chat(self, messages, **kwargs):
        from app.services.llm.types import LLMResponse, LLMToolCall

        self.calls += 1
        return LLMResponse(
            content="",
            model="fake",
            provider="fake",
            latency_ms=1,
            tool_calls=(
                LLMToolCall(
                    id="call-1",
                    name="travel_plan_create",
                    arguments=json.dumps({"destination": "杭州", "days": 3, "travelers": 2}),
                ),
            ),
        )


class FakeTravelService:
    def __init__(self, settings) -> None:
        self.settings = settings

    async def run(self, **kwargs):
        from app.services.travel.schemas import TravelResult

        return TravelResult(
            status="created",
            message="行程已生成。",
            rendered="### 杭州 3 天\n- 09:00 断桥",
            summary="杭州 3 天",
            plan_id="tp_graph",
            progress_summary={"steps": 3, "tools": ["生成方案"]},
        )


async def test_graph_returns_rendered_travel_plan_directly(monkeypatch) -> None:
    import app.agent.tools.travel as travel_module

    monkeypatch.setattr(travel_module, "TravelService", FakeTravelService)
    graph = LifeAgentGraph(TravelFakeLLM())

    state = await graph.ainvoke({"raw_message": "下周五去杭州玩三天", "context": {}})

    assert state["final_response"].startswith("### 杭州 3 天")
    assert state["tool_result"]["direct"] is True
    assert state["tool_result"]["plan_id"] == "tp_graph"
