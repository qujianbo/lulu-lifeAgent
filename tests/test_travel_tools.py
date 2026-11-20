import asyncio
from datetime import UTC, date, datetime, timedelta

import pytest

from app.agent.tools import travel as travel_tools
from app.agent.tools.base import ToolContext
from app.agent.tools.travel import (
    TravelCreateArgs,
    TravelReviseArgs,
    _create,
    _latest_plan,
    _next_saturday,
    _revise,
)
from app.config import Settings
from app.services.travel.schemas import TravelResult
from app.services.travel.tools import build_travel_tools
from tests.travel_helpers import sample_plan


def _ctx(history: tuple = ()) -> ToolContext:
    return ToolContext(
        None, None, "杭州三天", datetime.now(UTC), "Asia/Shanghai", [], history
    )


def _settings() -> Settings:
    return Settings(deepseek_api_key="test", travel_enabled=True)


def test_finalize_tool_renders_valid_plan() -> None:
    tools = {tool.name: tool for tool in build_travel_tools(settings=_settings(), ctx=_ctx())}

    payload = tools["finalize_itinerary"].invoke({"plan": sample_plan()})

    assert '"ok": true' in payload
    assert "Day 1" in payload


def test_validate_tool_reports_schema_errors() -> None:
    tools = {tool.name: tool for tool in build_travel_tools(settings=_settings(), ctx=_ctx())}

    payload = tools["validate_itinerary"].invoke({"plan": {"title": "缺少字段"}})

    assert '"ok": false' in payload
    assert "destination" in payload


def test_next_saturday_is_strictly_future() -> None:
    saturday = date(2026, 11, 14)

    assert _next_saturday(saturday) == saturday + timedelta(days=7)
    assert _next_saturday(date(2026, 11, 11)) == saturday


def test_latest_plan_requires_travel_marker() -> None:
    history = (
        {"role": "user", "content": "杭州", "related_entities": []},
        {
            "role": "assistant",
            "content": "### 旧行程",
            "related_entities": [{"type": "travel_plan"}],
        },
        {"role": "assistant", "content": "普通回答", "related_entities": []},
    )

    assert _latest_plan(history) == "### 旧行程"
    assert _latest_plan(()) is None


class FakeService:
    instances: list["FakeService"] = []

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.calls: list[dict] = []
        FakeService.instances.append(self)

    async def run(self, **kwargs) -> TravelResult:
        self.calls.append(kwargs)
        return TravelResult(
            status="created" if kwargs.get("mode", "create") == "create" else "updated",
            message="行程已生成。",
            rendered="### 杭州 3 天",
            summary="杭州 3 天",
            plan_id="tp_test",
            progress_summary={"steps": 3, "tools": ["生成方案"]},
        )


def test_create_tool_returns_direct_result(monkeypatch) -> None:
    monkeypatch.setattr(travel_tools, "TravelService", FakeService)
    settings = _settings()
    args = TravelCreateArgs(destination="杭州", days=3, travelers=2)

    result = asyncio.run(_create(settings, args, _ctx()))

    assert result.status == "success"
    assert result.data["direct"] is True
    assert result.data["plan_id"] == "tp_test"
    assert result.data["rendered"].startswith("### 杭州")


def test_create_tool_clarifies_when_dates_missing() -> None:
    args = TravelCreateArgs(destination="杭州")

    result = asyncio.run(_create(_settings(), args, _ctx()))

    assert result.status == "needs_clarification"
    assert result.data["missing"] == ["start_date", "days"]


def test_create_tool_rejects_too_long_trip() -> None:
    args = TravelCreateArgs(destination="杭州", days=9)

    result = asyncio.run(_create(_settings(), args, _ctx()))

    assert result.status == "needs_clarification"
    assert "最多支持" in result.content


def test_revise_requires_previous_plan() -> None:
    result = asyncio.run(
        _revise(_settings(), TravelReviseArgs(instruction="换第 2 天"), _ctx())
    )

    assert result.status == "needs_clarification"
    assert result.data["missing"] == ["previous_plan"]


@pytest.mark.asyncio
async def test_revise_passes_previous_plan(monkeypatch) -> None:
    monkeypatch.setattr(travel_tools, "TravelService", FakeService)
    history = (
        {
            "role": "assistant",
            "content": "### 旧行程",
            "related_entities": [{"type": "travel_plan"}],
        },
    )

    result = await _revise(
        _settings(), TravelReviseArgs(instruction="第 2 天换室内"), _ctx(history)
    )

    assert result.status == "success"
    call = FakeService.instances[-1].calls[-1]
    assert call["previous_plan"] == "### 旧行程"
    assert call["mode"] == "revise"
