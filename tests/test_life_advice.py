import json
import sqlite3
from pathlib import Path

import pytest

from app.agent.graph import LifeAgentGraph
from app.services.life_advice.index import DEFAULT_INDEX, publish
from app.services.life_advice.service import AdviceQuery, LifeAdviceService
from app.services.llm.streaming import text_sink
from app.services.llm.types import LLMResponse, LLMToolCall

service = LifeAdviceService(DEFAULT_INDEX, 5, 8000)


def test_book_retrieval_on_reference_questions():
    questions = Path(__file__).with_name("fixtures") / "life_advice_queries.tsv"
    missed = []
    supported = 0
    for line in questions.read_text().splitlines():
        if line.startswith("#"):
            continue
        query, labels = line.split("\t")
        result = service.query(AdviceQuery(query=query))
        if labels == "0":
            assert result["status"] == "not_found", query
            continue
        supported += 1
        expected = {int(n) for n in labels.split(",")}
        if not any(e["chapter"] in expected for e in result.get("evidence", [])):
            missed.append(query)
    assert len(missed) <= supported * 0.15, missed


def test_coverage_budget_references_and_version_change():
    overview = service.query(AdviceQuery(query="全书", mode="overview"))
    assert len(overview["evidence"][0]["text"].splitlines()) == 34
    with sqlite3.connect(DEFAULT_INDEX) as db:
        counts = db.execute("SELECT chapter, count(*) FROM items GROUP BY chapter").fetchall()
    for chapter, count in counts:
        summary = service.query(AdviceQuery(query="整章", chapter=chapter, mode="summary"))
        assert f"{count}. " in summary["evidence"][0]["text"]
    entry = service.query(AdviceQuery(query="押金", chapter=15, item=1))
    evidence = entry["evidence"][0]
    assert "备注：" in evidence["text"] and "#L" in evidence["url"]
    assert entry["source_version"] in evidence["url"]
    assert (
        service.query(AdviceQuery(query="追问", chapter=15, item=1, version="0" * 40))["status"]
        == "not_found"
    )
    tiny = LifeAdviceService(DEFAULT_INDEX, 1, 10)
    assert tiny.query(AdviceQuery(query="押金", chapter=15, item=1))["status"] == "not_found"


def test_sync_failure_preserves_published_index(tmp_path):
    target = tmp_path / "active.sqlite3"
    target.write_bytes(b"previous")
    with pytest.raises(FileNotFoundError):
        publish(tmp_path / "missing.tar.gz", "0" * 40, target)
    assert target.read_bytes() == b"previous"


async def test_agent_stream_uses_real_entries_and_appends_same_sources_to_final():
    class Model:
        async def chat(self, messages, **kwargs):
            payload = json.loads(messages[-1].content)
            if not payload["tool_result"]:
                call = LLMToolCall("1", "life_advice", json.dumps({"query": "租房押金"}))
                return LLMResponse("", "test", "test", 1, tool_calls=(call,))
            assert "text" not in payload["tool_result"]["evidence"][0]
            return LLMResponse("资料已检索。", "test", "test", 1)

        async def chat_stream(self, messages, **kwargs):
            assert messages[-1].content.count("租房时押金的数额、退还时间和扣减情形") >= 1
            assert "备注：" in messages[-1].content
            reply = "请先看第15章第1条。"
            await text_sink.get()(reply)
            return LLMResponse(reply, "test", "test", 1)

    chunks = []

    async def sink(chunk):
        chunks.append(chunk)

    token = text_sink.set(sink)
    try:
        state = await LifeAgentGraph(Model()).ainvoke({"raw_message": "人生避坑：租房押金"})
    finally:
        text_sink.reset(token)
    assert "".join(chunks) == state["final_response"]
    assert state["tool_result"]["evidence"][0]["url"] in chunks[-1]
    assert "CC BY 4.0" in chunks[-1]
