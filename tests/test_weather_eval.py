from pathlib import Path

import pytest

with pytest.MonkeyPatch.context() as module_path:
    module_path.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from scripts.eval_weather import evaluate_tool_case, load_cases, score_planner, score_tool

CASES = load_cases()


@pytest.mark.parametrize(
    "case", [case for case in CASES if case.get("tool")], ids=lambda case: case["id"]
)
async def test_weather_tool_corpus(case):
    checks = await evaluate_tool_case(case)
    assert checks["tool_case_pass"], [name for name, passed in checks.items() if not passed]


def test_correct_arguments_do_not_rescue_a_wrong_tool():
    arguments = {"city": "乌鲁木齐", "mode": "forecast", "day_offset": 1}
    case = {"route": "weather_query", "route_args": arguments}
    prediction = {"action": "call_tool", "tool_name": "web_search", "arguments": arguments}
    scores = score_planner(case, prediction)
    assert not scores["route_accuracy"]
    assert not scores["weather_arguments"]


def test_right_weather_tool_with_wrong_day_loses_argument_credit():
    case = {
        "route": "weather_query",
        "route_args": {"city": "杭州", "province": "浙江省", "mode": "forecast", "day_offset": 1},
    }
    prediction = {
        "action": "call_tool",
        "tool_name": "weather_query",
        "arguments": {"city": "杭州市", "province": "浙江", "mode": "forecast", "day_offset": 1},
    }
    assert score_planner(case, prediction)["weather_arguments"]
    prediction["arguments"]["day_offset"] = 2
    scores = score_planner(case, prediction)
    assert scores["route_accuracy"]
    assert not scores["weather_arguments"]


def test_weather_failure_cannot_claim_fresh_readings():
    case = {
        "tool": {
            "status": "failed",
            "error_code": "timestamp_out_of_range",
            "contains": ["报告已过期"],
            "excludes": ["气温"],
            "requests": 2,
        }
    }
    result = {
        "data": {"status": "failed", "error_code": "source_unavailable"},
        "answer": "报告已过期，当前气温 10℃",
        "requests": [],
    }
    scores = score_tool(case, result)
    assert not scores["tool_status"]
    assert not scores["tool_answer"]
    assert not scores["tool_requests"]
    assert not scores["tool_case_pass"]


def test_weather_success_requires_visible_provenance():
    source = "https://www.nmc.cn/publish/forecast/ABJ/beijing.html"
    published = "2026-11-20T15:50:00+08:00"
    case = {
        "tool": {
            "status": "success",
            "contains": ["气温 0℃"],
            "requests": 2,
            "source": source,
            "published_at": published,
        }
    }
    result = {
        "data": {
            "status": "success",
            "source": source,
            "published_at": "2026-11-20T15:50:00+08:00",
        },
        "answer": "气温 0℃",
        "requests": ["GET /rest/province/ABJ", "GET /rest/weather"],
    }
    scores = score_tool(case, result)
    assert scores["tool_answer"] and scores["tool_status"]
    assert not scores["tool_provenance"]
    assert not scores["tool_case_pass"]
    result["answer"] += f"\n发布时间 2026-11-20 15:50（北京时间） · [中央气象台]({source})"
    assert score_tool(case, result)["tool_provenance"]
    other = "https://www.nmc.cn/publish/forecast/AZJ/hangzhou.html"
    result["data"]["source"] = other
    result["answer"] = result["answer"].replace(source, other)
    assert not score_tool(case, result)["tool_provenance"]
