from datetime import datetime, timedelta

import httpx

from app.agent.tools.builtin import build_tool_registry
from app.services.weather.service import BEIJING, WeatherQuery, query_weather

NOW = datetime(2026, 11, 5, 16, 30, tzinfo=BEIJING)
STATION = {
    "city": "北京",
    "province": "北京市",
    "code": "example",
    "url": "/publish/forecast/ABJ/beijing.html",
}


async def lookup(args, now=NOW):
    def source(request):
        if request.url.path == "/rest/province/ABJ":
            return httpx.Response(200, json=[STATION])
        assert request.url.params["stationid"] == "example"
        record = {"station": STATION, "publish_time": "2026-11-05 15:50"}
        data = {
            "real": {**record, "weather": {"temperature": 0, "info": "-", "humidity": 9999}},
            "predict": {
                **record,
                "publish_time": "2026-11-05 20:00",
                "detail": [
                    {"date": "2026-11-06", "day": {"weather": {"temperature": "5", "info": "小雨"}}}
                ],
            },
        }
        return httpx.Response(200, json={"code": 0, "data": data})

    async with httpx.AsyncClient(transport=httpx.MockTransport(source)) as client:
        return await query_weather(args, now, client)


async def test_current_preserves_zero_and_rejects_expired_report():
    args = WeatherQuery(city="北京")
    current = await lookup(args)
    assert "0℃" in current["message"] and "9999" not in current["message"]
    assert current["kind"] == "observation" and current["source"].startswith("https://www.nmc.cn/")
    stale = await lookup(args, NOW + timedelta(hours=2))
    assert stale["status"] == "failed" and "0℃" not in stale["message"]


async def test_forecast_selects_requested_beijing_date_and_marks_forecast():
    result = await lookup(WeatherQuery(city="北京市", mode="forecast", day_offset=1))
    assert result["kind"] == "forecast" and "2026-11-06 预报" in result["message"]
    assert "小雨" in result["message"] and "5℃" in result["message"]


async def test_ambiguous_station_requires_province():
    assert build_tool_registry().has("weather_query")
    result = await lookup(WeatherQuery(city="朝阳"))
    assert result["status"] == "needs_clarification"
    assert "北京" in result["message"] and "辽宁" in result["message"]
