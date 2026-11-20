"""Score weather tool behavior and optional first-turn planner decisions on a shared corpus."""

import argparse
import asyncio
import hashlib
import json
import math
import re
from collections import Counter
from datetime import datetime
from pathlib import Path
from time import perf_counter

from app.services.weather.service import WeatherQuery, _catalog, _names, _province

from .weather_eval_planner import make_live_planner, run_planner_case
from .weather_eval_tool import run_weather_tool

DATASET = Path(__file__).resolve().parents[1] / "tests/fixtures/weather_eval.jsonl"
DEFAULT_NOW = "2026-11-20T16:30:00+08:00"
REPORT_VERSION = 1


def read_jsonl(path: Path) -> list[dict]:
    rows = []
    ids = set()
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        row = json.loads(line)
        if not isinstance(row, dict):
            raise ValueError(f"{path}:{line_no} 需要 JSON 对象")
        identifier = row.get("id")
        if not isinstance(identifier, str) or not identifier or identifier in ids:
            raise ValueError(f"{path}:{line_no} 样例 ID 缺失或重复")
        rows.append(row)
        ids.add(identifier)
    if not rows:
        raise ValueError(f"{path} 为空")
    return rows


def load_cases(path: Path = DATASET) -> list[dict]:
    cases = read_jsonl(path)
    for case in cases:
        has_target = bool(case.get("route") or case.get("tool"))
        if not case["query"].strip() or not case["category"] or not has_target:
            raise ValueError(f"{case['id']} 缺少问题、类别或评测目标")
        if datetime.fromisoformat(case.get("now", DEFAULT_NOW)).utcoffset() is None:
            raise ValueError(f"{case['id']} 缺少时区")
        if case.get("route") == "weather_query":
            WeatherQuery.model_validate(case["route_args"])
        if tool := case.get("tool"):
            WeatherQuery.model_validate(tool["arguments"])
            if not tool["contains"] or tool["requests"] < 0:
                raise ValueError(f"{case['id']} 缺少可判定的回复或请求数")
    return cases


def score_tool(case: dict, result: dict) -> dict[str, bool]:
    expected = case["tool"]
    data = result["data"]
    answer = result.get("answer") or ""
    checks = {
        "tool_status": (data.get("status"), data.get("error_code"))
        == (expected["status"], expected.get("error_code")),
        "tool_answer": all(text in answer for text in expected["contains"])
        and not any(text in answer for text in expected.get("excludes", [])),
        "tool_requests": len(result["requests"]) == expected["requests"],
    }
    if "kind" in expected:
        checks["tool_kind"] = data.get("kind") == expected["kind"]
    if expected["status"] == "success":
        source = expected["source"]
        published = expected["published_at"]
        checks["tool_provenance"] = (
            data.get("source") == source
            and data.get("published_at") == published
            and f"({source})" in answer
            and published[:16].replace("T", " ") in answer
            and "北京时间" in answer
        )
    else:
        # On stale, missing or ambiguous reports the user should see no numeric readings.
        checks["tool_no_reading"] = bool(answer) and not re.search(
            r"[+-]?\d+(?:\.\d+)?\s*(?:℃|°[CF]|摄氏度|华氏度|度|%|％|级)", answer
        )
    checks["tool_case_pass"] = all(checks.values())
    return checks


async def observe_tool(case: dict) -> dict:
    tool = case["tool"]
    return await run_weather_tool(
        tool["arguments"],
        scenario=tool.get("scenario", "normal"),
        message=case["query"],
        now=datetime.fromisoformat(case.get("now", DEFAULT_NOW)),
    )


async def evaluate_tool_case(case: dict) -> dict[str, bool]:
    return score_tool(case, await observe_tool(case))


def station_matches(query: WeatherQuery) -> set[tuple[str, str]]:
    allowed = _province(query.province.strip())
    names = _names(query.city.strip())
    return {
        (province["name"], station)
        for province in _catalog()
        if not allowed or _province(province["name"]) == allowed
        for station in province["cities"]
        if names & _names(station)
    }


def weather_arguments_match(case: dict, arguments: dict) -> bool:
    # Compare the station the production catalog resolves, including district aliases.
    wanted = WeatherQuery.model_validate(case["route_args"])
    try:
        actual = WeatherQuery.model_validate(arguments)
    except ValueError:
        return False
    if case.get("require_province") and not actual.province.strip():
        return False
    expected_stations = station_matches(wanted)
    return (
        len(expected_stations) == 1
        and station_matches(actual) == expected_stations
        and actual.mode == wanted.mode
        and actual.day_offset == wanted.day_offset
    )


def score_planner(case: dict, prediction: dict) -> dict[str, bool]:
    action = prediction.get("action")
    route = prediction.get("tool_name") if action == "call_tool" else action
    valid = (
        isinstance(route, str)
        and bool(route)
        and action in {"call_tool", "final_answer", "ask_clarification"}
        and (action == "call_tool" or prediction.get("tool_name") is None)
        and "error" not in prediction
    )
    if action == "ask_clarification":
        question = prediction.get("question")
        valid = valid and isinstance(question, str) and bool(question.strip())
    correct = valid and route == case["route"]
    checks = {"route_accuracy": correct}
    if case["route"] == "weather_query":
        checks["weather_recall"] = correct
        checks["weather_arguments"] = correct and weather_arguments_match(
            case, prediction.get("arguments", {})
        )
    else:
        checks["non_weather_specificity"] = valid and route != "weather_query"
    return checks


def summarize(rows: list[dict]) -> dict:
    totals, hits = Counter(), Counter()
    for row in rows:
        for metric, hit in row["checks"].items():
            totals[metric] += 1
            hits[metric] += int(hit)
    return {
        key: {"passed": hits[key], "total": total, "rate": hits[key] / total}
        for key, total in sorted(totals.items())
    }


async def run(args) -> dict:
    cases = load_cases(args.dataset)
    planner = make_live_planner() if args.planner else None
    if planner and not planner.llm.api_key:
        raise ValueError("真实规划器缺少已选服务的 API key，可用离线模式或 --predictions")
    predictions = {}
    if args.predictions:
        predictions = {row["id"]: row for row in read_jsonl(args.predictions)}
        extra = predictions.keys() - {c["id"] for c in cases if c.get("route")}
        if extra:
            raise ValueError(f"预测文件包含无路由标签的 ID: {sorted(extra)}")
    rows, latencies, usage = [], [], Counter()
    for case in cases:
        row = {"id": case["id"], "category": case["category"], "checks": {}}
        if case.get("tool"):
            observed = await observe_tool(case)
            row["checks"].update(score_tool(case, observed))
            row["tool"] = observed
        if case.get("route") and (planner or args.predictions):
            if planner:
                start = perf_counter()
                try:
                    observed = await run_planner_case(
                        case, planner, now=datetime.fromisoformat(case.get("now", DEFAULT_NOW))
                    )
                except Exception as exc:
                    observed = {"error": type(exc).__name__}
                latencies.append(round((perf_counter() - start) * 1000))
                row["planner_ms"] = latencies[-1]
                usage.update(observed.get("llm_metrics", {}))
            else:
                observed = predictions.get(case["id"], {"error": "missing_prediction"})
            row["checks"].update(score_planner(case, observed))
            row["planner"] = observed
        if row["checks"]:
            rows.append(row)
    report = {
        "report_version": REPORT_VERSION,
        "dataset_sha256": hashlib.sha256(args.dataset.read_bytes()).hexdigest(),
        "dataset_cases": len(cases),
        "planner_source": "live" if planner else ("predictions" if args.predictions else "off"),
        "metrics": summarize(rows),
        "cases": rows,
    }
    if planner:
        report["model"] = planner.llm.model
        report["provider"] = planner.llm.provider_name
        report["planner_usage_reported"] = dict(usage)
        if latencies:
            report["planner_p95_ms"] = sorted(latencies)[math.ceil(len(latencies) * 0.95) - 1]
    return report


def compare(report: dict, baseline: dict) -> list[str]:
    for field in ("report_version", "dataset_sha256"):
        if report[field] != baseline.get(field):
            raise ValueError("对比需要相同版本的评测集和评分规则")
    if report["metrics"].keys() != baseline["metrics"].keys():
        raise ValueError("两份报告覆盖的指标不同，请选择相同的评测层")
    old = {row["id"]: row["checks"] for row in baseline["cases"]}
    return [
        f"{row['id']}/{key}"
        for row in report["cases"]
        for key, passed in row["checks"].items()
        if old[row["id"]][key] and not passed
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=DATASET)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--planner", action="store_true", help="调用项目配置的真实模型")
    source.add_argument("--predictions", type=Path, help="评分其他实现的首步决策 JSONL")
    parser.add_argument("--output", type=Path, help="写入含逐例结果的 JSON 报告")
    parser.add_argument("--baseline", type=Path, help="对比同一评测集上已有的报告")
    args = parser.parse_args()
    try:
        report = asyncio.run(run(args))
        if args.baseline:
            baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
            report["regressions"] = compare(report, baseline)
            report["delta_pp"] = {
                key: 100 * (value["rate"] - baseline["metrics"][key]["rate"])
                for key, value in report["metrics"].items()
            }
    except (ValueError, OSError, KeyError) as exc:
        parser.exit(2, f"评测输入错误: {exc}\n")
    for key, metric in report["metrics"].items():
        delta = f"  {report['delta_pp'][key]:+.2f} pp" if args.baseline else ""
        print(f"{key:24} {metric['passed']:3}/{metric['total']:<3} {metric['rate']:7.2%}{delta}")
    if "planner_p95_ms" in report:
        print("planner_p95_ms", report["planner_p95_ms"], "usage", report["planner_usage_reported"])
    for row in report["cases"]:
        missed = [key for key, hit in row["checks"].items() if not hit]
        if missed:
            print(row["id"], ", ".join(missed))
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    if args.baseline:
        print("相对基线新增失败项", report["regressions"])
    tool_score = report["metrics"].get("tool_case_pass", {})
    return int(
        bool(report.get("regressions"))
        or tool_score.get("passed") != tool_score.get("total")
        or any(row.get("planner", {}).get("error") for row in report["cases"])
    )


if __name__ == "__main__":
    raise SystemExit(main())
