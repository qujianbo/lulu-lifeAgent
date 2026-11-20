import json
from datetime import UTC, date, datetime, timedelta

import pytest
from langchain_core.messages import AIMessage, ToolMessage

from app.agent.progress import progress_sink
from app.agent.tools.base import ToolContext
from app.config import Settings
from app.services.travel.schemas import TravelConstraints
from app.services.travel.service import StepState, TravelService, consume_update
from tests.travel_helpers import sample_plan


def _ctx() -> ToolContext:
    return ToolContext(
        None, None, "杭州三天", datetime.now(UTC), "Asia/Shanghai", [], ()
    )


def _constraints(days: int = 3) -> TravelConstraints:
    return TravelConstraints(
        destination="杭州",
        start_date=date.today() + timedelta(days=1),
        days=days,
        travelers=2,
    )


class FakeAgent:
    def __init__(self, *, finalize: bool = True) -> None:
        self.finalize = finalize

    async def astream(self, inputs, **kwargs):
        todos = [
            {"content": "确认日期与预算", "status": "completed"},
            {"content": "排每日行程", "status": "in_progress"},
        ]
        yield {
            "model": {
                "messages": [
                    AIMessage(
                        content="",
                        tool_calls=[
                            {"id": "c1", "name": "write_todos", "args": {"todos": todos}}
                        ],
                    )
                ]
            }
        }
        yield {
            "tools": {
                "todos": todos,
                "messages": [ToolMessage(content="ok", tool_call_id="c1", name="write_todos")],
            }
        }
        if not self.finalize:
            return
        rendered = "### 杭州 3 天\n- 09:00 断桥"
        payload = {
            "ok": True,
            "plan_id": "tp_test",
            "summary": "杭州 3 天 · 2 人",
            "rendered": rendered,
            "warnings": [],
        }
        yield {
            "model": {
                "messages": [
                    AIMessage(
                        content="",
                        tool_calls=[
                            {"id": "c2", "name": "finalize_itinerary", "args": {"plan": {}}}
                        ],
                    )
                ]
            }
        }
        yield {
            "tools": {
                "messages": [
                    ToolMessage(
                        content=json.dumps(payload),
                        tool_call_id="c2",
                        name="finalize_itinerary",
                    )
                ]
            }
        }


def test_consume_update_tracks_todos_tools_and_final_payload() -> None:
    state = StepState()
    updates = [
        {
            "model": {
                "messages": [
                    AIMessage(
                        content="",
                        tool_calls=[
                            {"id": "x", "name": "validate_itinerary", "args": {"plan": {}}}
                        ],
                    )
                ]
            }
        },
        {
            "tools": {
                "messages": [
                    ToolMessage(
                        content=json.dumps(
                            {"ok": True, "plan_id": "tp_1", "rendered": "### 行程", "summary": "s"}
                        ),
                        tool_call_id="x",
                        name="finalize_itinerary",
                    )
                ]
            }
        },
    ]
    events = []
    for update in updates:
        events.extend(consume_update(update, state))

    assert state.final is not None and state.final["plan_id"] == "tp_1"
    assert [event["status"] for event in events if event["kind"] == "tool"] == [
        "running",
        "success",
    ]
    assert state.tools["x"]["label"] == "校验行程"


@pytest.mark.asyncio
async def test_service_emits_progress_and_returns_rendered_plan() -> None:
    events: list[dict] = []

    async def sink(payload: dict) -> None:
        events.append(payload)

    settings = Settings(deepseek_api_key="test", travel_enabled=True)
    service = TravelService(settings, agent_factory=lambda tools: FakeAgent())
    token = progress_sink.set(sink)
    try:
        result = await service.run(ctx=_ctx(), constraints=_constraints())
    finally:
        progress_sink.reset(token)

    assert result.status == "created"
    assert result.plan_id == "tp_test"
    assert "杭州" in result.rendered
    assert [event["kind"] for event in events] == ["todos", "tool", "tool"]
    assert result.progress_summary["steps"] == 2
    assert result.progress_summary["tools"] == ["生成方案"]


@pytest.mark.asyncio
async def test_service_marks_missing_finalize_as_failed() -> None:
    settings = Settings(deepseek_api_key="test", travel_enabled=True)
    service = TravelService(settings, agent_factory=lambda tools: FakeAgent(finalize=False))

    result = await service.run(ctx=_ctx(), constraints=_constraints())

    assert result.status == "failed"
    assert "没有完成" in result.message


@pytest.mark.asyncio
async def test_revise_keeps_previous_plan_and_reports_replacement() -> None:
    settings = Settings(deepseek_api_key="test", travel_enabled=True)
    service = TravelService(settings, agent_factory=lambda tools: FakeAgent())

    result = await service.run(
        ctx=_ctx(),
        constraints=None,
        mode="revise",
        previous_plan="### 旧行程\n- 09:00 旧地点",
        instruction="第 2 天换成室内",
    )

    assert result.status == "updated"
    assert "上一版不再保留" in result.message


def test_sample_plan_is_renderable() -> None:
    from app.services.travel.render import render_plan
    from app.services.travel.schemas import TravelPlan

    plan = TravelPlan.model_validate(sample_plan())
    assert "Day 3" in render_plan(plan)
