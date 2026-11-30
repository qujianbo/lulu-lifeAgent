"""Exercise the registered weather tool against a deterministic, offline NMC fixture.

Locations are resolved by the application's shipped station catalog. The separate HTTP
fixture supplies synthetic station IDs and reports indexed by province and station ID.
"""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from app.agent.graph import LifeAgentGraph, _direct_tool_response
from app.agent.state import AgentState
from app.agent.tools import builtin
from app.agent.tools.base import ToolContext
from app.services.weather.service import BEIJING


@dataclass(frozen=True)
class Station:
    province_code: str
    province: str
    city: str
    slug: str
    temperature: int

    @property
    def code(self) -> str:
        return f"fixture-{self.province_code}-{self.slug}"

    def metadata(self) -> dict:
        return {
            "code": self.code,
            "province": self.province,
            "city": self.city,
            "url": f"/publish/forecast/{self.province_code}/{self.slug}.html",
        }


STATIONS = (
    Station("ABJ", "北京市", "北京", "beijing", 0),
    Station("ABJ", "北京市", "海淀", "haidian", 3),
    Station("ABJ", "北京市", "朝阳", "chaoyang", 4),
    Station("ABJ", "北京市", "通州", "tongzhou", 6),
    Station("AZJ", "浙江省", "杭州", "hangzhou", 12),
    Station("AZJ", "浙江省", "鄞州（宁波）", "yinzhou", 14),
    Station("AXJ", "新疆维吾尔自治区", "乌鲁木齐", "wulumuqi", -5),
    Station("AJS", "江苏省", "通州", "tongzhou", 9),
    Station("ALN", "辽宁省", "朝阳", "chaoyang", -1),
)
SCENARIOS = {
    "normal",
    "observation_stale",
    "forecast_stale",
    "forecast_missing_day",
    "provider_error",
    "http_error",
    "invalid_fields",
    "station_mismatch",
    "sentinel_fields",
    "forecast_future",
    "observation_future",
}
# Production constructs its own HTTP client. Scope the temporary factory to the tool
# module and serialize evaluations that use it, including concurrent calls by a runner.
_client_patch_lock = asyncio.Lock()


def _report(station: Station, now: datetime, scenario: str) -> dict:
    local = now.astimezone(BEIJING)
    meta = station.metadata()
    if scenario == "station_mismatch":
        meta["code"] = "mismatched-station"
    observation_age_minutes = {"observation_stale": 120, "observation_future": -15}.get(
        scenario, 40
    )
    forecast_age_hours = {"forecast_stale": 25, "forecast_future": -4}.get(scenario, 2)
    real = {
        "station": meta,
        "publish_time": (local - timedelta(minutes=observation_age_minutes)).strftime(
            "%Y-%m-%d %H:%M"
        ),
        "weather": {"info": "晴", "temperature": station.temperature, "humidity": 55},
        "wind": {"direct": "北风", "power": "3级"},
    }
    if scenario in {"sentinel_fields", "invalid_fields"}:
        real["weather"] = {
            "info": "-",
            "humidity": 9999,
            "temperature": 0 if scenario == "sentinel_fields" else 9999,
        }
        real["wind"] = {}
    days = []
    for offset in range(7):
        day_temp = station.temperature + 5 + offset
        night_temp = station.temperature - 2 + offset
        day = {"info": "小雨", "temperature": day_temp}
        night = {"info": "阴", "temperature": night_temp}
        if scenario == "invalid_fields":
            day = night = {"info": "-", "temperature": 9999}
        days.append(
            {
                "date": (local.date() + timedelta(days=offset)).isoformat(),
                "day": {"weather": day},
                "night": {"weather": night},
            }
        )
    predict = {
        "station": meta,
        "publish_time": (local - timedelta(hours=forecast_age_hours)).strftime("%Y-%m-%d %H:%M"),
        "detail": [] if scenario == "forecast_missing_day" else days,
    }
    return {"code": 0, "data": {"real": real, "predict": predict}}


async def run_weather_tool(
    arguments: dict,
    *,
    scenario: str = "normal",
    message: str = "",
    now: datetime,
) -> dict:
    """Return the production tool payload, direct reply and intercepted HTTP requests."""
    if scenario not in SCENARIOS:
        raise ValueError(f"Unknown weather fixture scenario: {scenario}")
    if now.utcoffset() is None:
        raise ValueError("Weather evaluation clock must specify a timezone")
    requests: list[str] = []

    def source(request: httpx.Request) -> httpx.Response:
        url = request.url
        requests.append(f"{request.method} {url.raw_path.decode('ascii')}")
        if request.method != "GET" or url.host != "www.nmc.cn":
            return httpx.Response(404)
        if url.path.startswith("/rest/province/"):
            if scenario == "http_error":
                return httpx.Response(503)
            code = url.path.removeprefix("/rest/province/")
            stations = [s.metadata() for s in STATIONS if s.province_code == code]
            return httpx.Response(200, json=stations)
        if url.path == "/rest/weather":
            if scenario == "provider_error":
                return httpx.Response(200, json={"code": 1, "data": None})
            station = next((s for s in STATIONS if s.code == url.params.get("stationid")), None)
            if station is not None:
                return httpx.Response(200, json=_report(station, now, scenario))
        return httpx.Response(404)

    graph = LifeAgentGraph(llm=None)
    ctx = ToolContext(
        user_id=None,
        session_id=None,
        raw_message=message,
        now=now,
        timezone="Asia/Shanghai",
        memories=[],
    )
    factory = partial(httpx.AsyncClient, transport=httpx.MockTransport(source))
    async with _client_patch_lock:
        with patch.object(builtin, "httpx", SimpleNamespace(AsyncClient=factory)):
            with patch.object(graph, "_tool_context", return_value=ctx):
                state = await graph.tool_executor(
                    AgentState(planner={"tool_name": "weather_query", "arguments": arguments})
                )
    return {
        "data": state["tool_result"],
        "answer": _direct_tool_response(state),
        "requests": requests,
    }
