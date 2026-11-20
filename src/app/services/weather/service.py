"""China NMC station reports and daily forecasts. All provider times are Beijing time."""

import json
import re
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import httpx
from pydantic import BaseModel, Field

HOST = "https://www.nmc.cn"
BEIJING = ZoneInfo("Asia/Shanghai")


class WeatherQuery(BaseModel):
    city: str = Field(min_length=1, max_length=50, description="城市或区县名称，例如杭州、海淀")
    province: str = Field(default="", max_length=30, description="用户已明确的省级行政区")
    mode: Literal["current", "forecast"] = "current"
    day_offset: int = Field(default=0, ge=0, le=6, description="预报日期：今天0，明天1，后天2")


def _province(name: str) -> str:
    return re.sub(r"(壮族自治区|回族自治区|维吾尔自治区|自治区|特别行政区|省|市)$", "", name)


def _names(city: str) -> set[str]:
    parts = re.split(r"[（）()]", city)
    return {n for p in parts if p for n in (p, re.sub(r"[市县区]$", "", p)) if n}


@lru_cache(maxsize=1)
def _catalog() -> list[dict]:
    return json.loads(Path(__file__).with_name("stations.json").read_text(encoding="utf-8"))


def _field(value) -> str:
    return "" if value in (None, "", "-", "9999", "9999.0", 9999) else str(value)


def _reading(value, low: float, high: float) -> str:
    try:
        n = float(value)
    except (ValueError, TypeError):
        return ""
    return f"{n:g}" if low <= n <= high else ""


def _report(data: dict, args: WeatherQuery, now: datetime, station: dict) -> dict:
    forecast = args.mode == "forecast" or args.day_offset > 0
    record = data["predict" if forecast else "real"]
    remote = record["station"]
    if remote["code"] != station["code"] or remote["city"] != station["city"]:
        raise ValueError("station mismatch")
    path = remote["url"]
    if not re.fullmatch(r"/publish/forecast/[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+\.html", path):
        raise ValueError("invalid station URL")
    source = HOST + path
    published = datetime.strptime(record["publish_time"], "%Y-%m-%d %H:%M").replace(tzinfo=BEIJING)
    age = now - published
    limit = timedelta(hours=24) if forecast else timedelta(minutes=90)
    location = f"{remote['province']} · {remote['city']}"
    meta = {
        "location": location,
        "source": source,
        "published_at": published.isoformat(),
        "kind": "forecast" if forecast else "observation",
    }
    label = "预报时次" if forecast else "发布时间"
    footer = f"{label} {published:%Y-%m-%d %H:%M}（北京时间） · [中央气象台]({source})"
    # NMC may serve the upcoming forecast cycle several hours before its nominal time.
    lead = timedelta(hours=6) if forecast else timedelta(minutes=5)
    if not -lead <= age <= limit:
        return {
            **meta,
            "status": "failed",
            "error_code": "timestamp_out_of_range",
            "message": f"{location} 的最新报告时间超出可用范围，暂时无法确认天气。\n{footer}",
        }
    if forecast:
        target = (now + timedelta(days=args.day_offset)).date()
        entry = next((r for r in record["detail"] if date.fromisoformat(r["date"]) == target), None)
        if not entry:
            return {**meta, "status": "not_found", "message": f"暂无 {target} 的预报。\n{footer}"}
        fields = []
        for key, label in (("day", "白天"), ("night", "夜间")):
            part = entry.get(key, {}).get("weather", {})
            sky = _field(part.get("info"))
            temp = _reading(part.get("temperature"), -90, 65)
            details = "，".join(v for v in (sky, temp + "℃" if temp else "") if v)
            if details:
                fields.append(f"{label}：{details}")
        heading = f"{location} · {target} 预报"
    else:
        weather = record["weather"]
        temperature = _reading(weather.get("temperature"), -90, 65)
        humidity = _reading(weather.get("humidity"), 0, 100)
        wind = record.get("wind") or {}
        fields = [
            v
            for v in (
                _field(weather.get("info")),
                f"气温 {temperature}℃" if temperature else "",
                f"湿度 {humidity}%" if humidity else "",
                _field(wind.get("direct")) + _field(wind.get("power")),
            )
            if v
        ]
        heading = f"{location} · 最新实况"
    if not fields:
        raise ValueError("no valid weather fields")
    return {
        **meta,
        "status": "success",
        "message": heading + "\n" + "，".join(fields) + "\n" + footer,
    }


async def query_weather(args: WeatherQuery, now: datetime, client: httpx.AsyncClient) -> dict:
    candidates = [
        (p, city)
        for p in _catalog()
        if not args.province or _province(p["name"]) == _province(args.province.strip())
        for city in p["cities"]
        if _names(city) & _names(args.city.strip())
    ]
    if len(candidates) != 1:
        choices = "、".join(f"{p['name']}{c}" for p, c in candidates[:8])
        return {
            "status": "needs_clarification",
            "message": (
                f"找到多个同名地点：{choices}。你想查哪一个？"
                if choices
                else "中央气象台站点目录中没有匹配到该地点，请提供国内省份和城市或区县名。"
            ),
        }
    province, name = candidates[0]
    try:
        response = await client.get(f"{HOST}/rest/province/{province['code']}")
        response.raise_for_status()
        stations = [
            s for s in response.json() if s["city"] == name and s["province"] == province["name"]
        ]
        if len(stations) != 1:
            raise ValueError("station unavailable")
        station = stations[0]
        response = await client.get(f"{HOST}/rest/weather", params={"stationid": station["code"]})
        response.raise_for_status()
        payload = response.json()
        if payload["code"] != 0:
            raise ValueError("provider error")
        return _report(payload["data"], args, now.astimezone(BEIJING), station)
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
        return {
            "status": "failed",
            "error_code": "source_unavailable",
            "message": "暂时无法从中央气象台取得有效的天气报告，请稍后再查。",
        }
