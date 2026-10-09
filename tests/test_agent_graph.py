import json
from decimal import Decimal

from app.agent.graph import LifeAgentGraph, _conversation_messages
from app.agent.planner import _bounded_history
from app.agent.tools import builtin
from app.services.agent_memory import (
    MemoryDeleteResult,
    MemoryItem,
    MemorySearchResult,
    MemoryWriteResult,
)
from app.services.briefing.rss import BriefingArticle
from app.services.commodities import CommodityQuote, CommodityQuoteResult
from app.services.llm.types import LLMResponse
from app.services.markets import MarketHotspot, MarketQuote, MarketQuoteResult
from app.services.web_search.service import WebSearchItem, WebSearchResult


class FakeLLM:
    async def chat(self, messages, *args, **kwargs) -> LLMResponse:
        if "工具规划器" in messages[0].content:
            payload = json.loads(messages[-1].content)
            user_message = payload["user_message"]
            decision = {
                "action": "final_answer",
                "tool_name": None,
                "arguments": {},
                "domain": "general_qa",
                "confidence": 0.99,
                "reason": "测试规划",
                "question": None,
            }
            if payload.get("tool_result"):
                return LLMResponse(
                    content=json.dumps(decision, ensure_ascii=False),
                    model="fake-model",
                    provider="fake",
                    latency_ms=1,
                    finish_reason="stop",
                    input_tokens=30,
                    output_tokens=10,
                    total_tokens=40,
                )
            if "提醒" in user_message or "待办" in user_message:
                decision.update(
                    action="call_tool",
                    tool_name="todo_create",
                    arguments={"raw_text": user_message},
                    domain="todo",
                )
            if "记住" in user_message:
                decision.update(
                    action="call_tool",
                    tool_name="memory_save",
                    arguments={"raw_text": user_message},
                    domain="memory",
                )
            if "忘掉" in user_message:
                decision.update(
                    action="call_tool",
                    tool_name="memory_delete",
                    arguments={"query": user_message},
                    domain="memory",
                )
            if "记账" in user_message:
                decision.update(
                    action="call_tool",
                    tool_name="memo_create",
                    arguments={"raw_text": user_message},
                    domain="memo",
                )
            if "科技新闻" in user_message or "AI 资讯" in user_message:
                decision.update(
                    action="call_tool",
                    tool_name="news_tech_ai",
                    arguments={"limit": 5},
                    domain="news",
                )
            if "大宗商品" in user_message:
                decision.update(
                    action="call_tool",
                    tool_name="news_commodities",
                    arguments={"limit": 5},
                    domain="news",
                )
            if "订阅" in user_message or "简报" in user_message:
                decision.update(
                    action="call_tool",
                    tool_name="briefing_preview",
                    arguments={"raw_text": user_message},
                    domain="briefing",
                )
            if "市场行情" in user_message:
                decision.update(
                    action="call_tool",
                    tool_name="market_overview",
                    arguments={"market": "A股", "include_hotspots": True},
                    domain="market",
                )
            elif "板块" in user_message:
                decision.update(
                    action="call_tool",
                    tool_name="market_hotspots",
                    arguments={"market": "A股", "limit": 5},
                    domain="market",
                )
            elif "金价" in user_message or "黄金" in user_message:
                decision.update(
                    action="call_tool",
                    tool_name="commodity_quote",
                    arguments={
                        "query": "黄金" if "一克" in user_message else user_message,
                    },
                    domain="commodity",
                )
            elif any(word in user_message for word in ("股票", "证券", "AAPL", "指数")):
                decision.update(
                    action="call_tool",
                    tool_name="market_quote",
                    arguments={"query": user_message, "market": "auto"},
                    domain="market",
                )
            elif "搜索" in user_message or "查资料" in user_message:
                decision.update(
                    action="call_tool",
                    tool_name="web_search",
                    arguments={"query": user_message, "limit": 3},
                    domain="web",
                )
            return LLMResponse(
                content=json.dumps(decision, ensure_ascii=False),
                model="fake-model",
                provider="fake",
                latency_ms=1,
                finish_reason="stop",
                input_tokens=20,
                output_tokens=5,
                total_tokens=25,
            )
        return LLMResponse(
            content="图回复正常",
            model="fake-model",
            provider="fake",
            latency_ms=3,
            finish_reason="stop",
        )


class RepeatToolLLM(FakeLLM):
    async def chat(self, messages, *args, **kwargs) -> LLMResponse:
        if "工具规划器" in messages[0].content:
            decision = {
                "action": "call_tool",
                "tool_name": "market_quote",
                "arguments": {"query": "上证指数", "market": "auto"},
                "domain": "market",
                "confidence": 0.99,
                "reason": "模拟模型重复调用同一工具",
                "question": None,
            }
            return LLMResponse(
                content=json.dumps(decision, ensure_ascii=False),
                model="fake-model",
                provider="fake",
                latency_ms=1,
                finish_reason="stop",
            )
        return await super().chat(messages, *args, **kwargs)


class FakeMemoryService:
    def __init__(self) -> None:
        self.search_queries: list[str] = []
        self.write_count = 0

    async def search(self, *, user_id: int, query: str, limit: int | None = None):
        self.search_queries.append(query)
        return MemorySearchResult(
            items=[
                MemoryItem(
                    memory_id="mem_1",
                    content="用户资讯更关注 AI 和财经。",
                    score=0.92,
                )
            ],
            latency_ms=1,
        )

    async def add_conversation(self, *, user_id: int, messages: list):
        self.write_count += 1
        return MemoryWriteResult(status="succeeded")

    async def add_manual(self, *, user_id: int, content: str):
        return MemoryWriteResult(
            status="succeeded",
            items=[MemoryItem(memory_id="mem_2", content=content)],
        )

    async def delete(self, *, user_id: int, query: str | None = None, memory_id: str | None = None):
        return MemoryDeleteResult(status="deleted", message="记忆已删除。")


class FakeLifeRecordService:
    async def create_from_text(self, *, user_id: int, text: str):
        class Result:
            status = "created"
            message = "备忘录已保存。"
            needs_clarification = False
            record = None

        return Result()

    async def list_active(self, *, user_id: int, record_type: str | None = None, limit: int = 20):
        return []


class FakeBriefingService:
    async def handle_from_text(
        self,
        *,
        user_id: int,
        text: str,
        memory_topics=None,
        timezone: str = "Asia/Shanghai",
    ):
        class Result:
            status = "preview"
            message = "当前先返回资讯偏好预览。"
            subscription = None
            preview_topics = ["AI"]

        return Result()


class FakeMarketService:
    async def query_from_text(self, text: str):
        return MarketQuoteResult(
            status="success",
            message="证券基础信息查询成功。",
            quotes=[_fake_quote()],
        )

    async def query_hotspots(self, *, limit: int = 5):
        return MarketQuoteResult(
            status="success",
            message="热门板块查询成功。",
            quotes=[],
            hotspots=[_fake_hotspot()],
        )

    async def query_market_overview(self, *, hotspot_limit: int = 3):
        return MarketQuoteResult(
            status="success",
            message="市场概览查询成功。",
            quotes=[_fake_quote()],
            hotspots=[_fake_hotspot()],
        )


class FakeCommodityService:
    def __init__(self) -> None:
        self.last_query: str | None = None

    async def query_from_text(self, text: str):
        self.last_query = text
        return CommodityQuoteResult(
            status="success",
            message="商品行情查询成功。",
            items=[
                CommodityQuote(
                    symbol="GC=F",
                    name="COMEX 黄金期货",
                    price=Decimal("4198.6"),
                    currency="USD",
                    unit="美元/盎司",
                    exchange="COMEX",
                    exchange_time="2026-06-12T01:35:00-04:00",
                )
            ],
        )


class FakeWebSearchService:
    async def search(self, query: str, *, limit: int = 5):
        return WebSearchResult(
            status="success",
            message="搜索成功。",
            query=query,
            items=[
                WebSearchItem(
                    title="测试搜索结果",
                    link="https://example.com/search-result",
                    snippet="这是一条用于验证 web_search 工具链路的摘要。",
                    source="example.com",
                )
            ],
        )


def _fake_quote() -> MarketQuote:
    return MarketQuote(
        symbol="000001.SS",
        name="上证指数",
        market="上交所",
        currency="CNY",
        price=Decimal("3888.88"),
        change=Decimal("12.34"),
        change_percent=Decimal("0.32"),
        exchange_time="2026-06-11T14:30:00+00:00",
    )


def _fake_hotspot() -> MarketHotspot:
    return MarketHotspot(
        board_type="行业板块",
        code="BK0001",
        name="半导体",
        price=Decimal("1000"),
        change_percent=Decimal("3.21"),
        main_net_inflow=Decimal("123456789"),
    )


async def test_agent_graph_routes_create_reminder() -> None:
    graph = LifeAgentGraph(FakeLLM())

    result = await graph.ainvoke({"raw_message": "明早 8 点待办：带身份证"})

    assert result["intent"] == "todo_create"
    assert result["planner"]["tool_name"] == "todo_create"
    assert result["tool_result"]["tool"] == "todo_create"
    assert result["tool_result"]["status"] == "failed"
    assert result["tool_trace"][0]["tool_name"] == "todo_create"
    assert result["final_response"] == "图回复正常"


async def test_agent_graph_routes_memory_update() -> None:
    graph = LifeAgentGraph(FakeLLM(), memory_service=FakeMemoryService())

    result = await graph.ainvoke({"raw_message": "记住我以后资讯更关注 AI 和财经", "user_id": 1})

    assert result["intent"] == "memory_save"
    assert result["planner"]["tool_name"] == "memory_save"
    assert result["tool_result"]["tool"] == "memory_save"
    assert result["tool_result"]["status"] == "succeeded"
    assert result["final_response"] == "图回复正常"
    assert result["context"]["memory_trace"]["count"] == 1


async def test_agent_graph_routes_memory_delete() -> None:
    graph = LifeAgentGraph(FakeLLM(), memory_service=FakeMemoryService())

    result = await graph.ainvoke({"raw_message": "忘掉记忆 #1", "user_id": 1})

    assert result["intent"] == "memory_delete"
    assert result["planner"]["tool_name"] == "memory_delete"
    assert result["tool_result"]["tool"] == "memory_delete"
    assert result["tool_result"]["status"] == "deleted"


async def test_agent_graph_routes_life_record_create() -> None:
    graph = LifeAgentGraph(FakeLLM(), life_record_service=FakeLifeRecordService())

    result = await graph.ainvoke({"raw_message": "记账 午饭花了 35 元", "user_id": 1})

    assert result["intent"] == "memo_create"
    assert result["planner"]["tool_name"] == "memo_create"
    assert result["tool_result"]["tool"] == "memo_create"
    assert result["tool_result"]["status"] == "created"


async def test_agent_graph_routes_briefing() -> None:
    graph = LifeAgentGraph(FakeLLM(), briefing_service=FakeBriefingService())

    result = await graph.ainvoke({"raw_message": "每天早上订阅 AI 简报", "user_id": 1})

    assert result["intent"] == "briefing_preview"
    assert result["planner"]["tool_name"] == "briefing_preview"
    assert result["tool_result"]["tool"] == "briefing_preview"
    assert result["tool_result"]["status"] == "preview"


async def test_agent_graph_routes_tech_ai_news(monkeypatch) -> None:
    async def fake_fetch_rss_articles(*, rss_urls, limit=5, timeout_seconds=10):
        return [BriefingArticle(title="AI 模型更新", link="https://example.com/ai", source="rss")]

    monkeypatch.setattr(builtin, "fetch_rss_articles", fake_fetch_rss_articles)
    graph = LifeAgentGraph(FakeLLM())

    result = await graph.ainvoke({"raw_message": "今天有什么科技新闻", "user_id": 1})

    assert result["intent"] == "news_tech_ai"
    assert result["planner"]["tool_name"] == "news_tech_ai"
    assert result["tool_result"]["tool"] == "news_tech_ai"
    assert result["tool_result"]["status"] == "success"
    assert "科技 AI 资讯" in result["final_response"]
    assert "AI 模型更新" in result["final_response"]


async def test_agent_graph_routes_commodity_news(monkeypatch) -> None:
    async def fake_fetch_rss_articles(*, rss_urls, limit=5, timeout_seconds=10):
        return [BriefingArticle(title="Oil prices move higher", link=None, source="rss")]

    monkeypatch.setattr(builtin, "fetch_rss_articles", fake_fetch_rss_articles)
    graph = LifeAgentGraph(FakeLLM())

    result = await graph.ainvoke({"raw_message": "国际大宗商品有什么新闻", "user_id": 1})

    assert result["intent"] == "news_commodities"
    assert result["planner"]["tool_name"] == "news_commodities"
    assert result["tool_result"]["tool"] == "news_commodities"
    assert result["tool_result"]["status"] == "success"
    assert "国际大宗商品资讯" in result["final_response"]
    assert "Oil prices" in result["final_response"]


async def test_agent_graph_routes_stock_query_with_direct_response() -> None:
    graph = LifeAgentGraph(FakeLLM(), market_service=FakeMarketService())

    result = await graph.ainvoke({"raw_message": "查一下上证指数", "user_id": 1})

    assert result["intent"] == "market_quote"
    assert result["planner"]["tool_name"] == "market_quote"
    assert result["tool_result"]["tool"] == "market_quote"
    assert result["tool_result"]["status"] == "success"
    assert result["provider"] == "local"
    assert "上证指数" in result["final_response"]
    assert "确认" not in result["final_response"]


async def test_agent_graph_routes_market_hotspots_with_direct_response() -> None:
    graph = LifeAgentGraph(FakeLLM(), market_service=FakeMarketService())

    result = await graph.ainvoke({"raw_message": "那今天的热门板块是哪些", "user_id": 1})

    assert result["intent"] == "market_hotspots"
    assert result["planner"]["tool_name"] == "market_hotspots"
    assert result["tool_result"]["tool"] == "market_hotspots"
    assert result["tool_result"]["status"] == "success"
    assert result["provider"] == "local"
    assert "今日热门板块" in result["final_response"]
    assert "半导体" in result["final_response"]


async def test_agent_graph_routes_market_overview_with_direct_response() -> None:
    graph = LifeAgentGraph(FakeLLM(), market_service=FakeMarketService())

    result = await graph.ainvoke({"raw_message": "今天市场行情如何", "user_id": 1})

    assert result["intent"] == "market_overview"
    assert result["planner"]["tool_name"] == "market_overview"
    assert result["tool_result"]["tool"] == "market_overview"
    assert result["tool_result"]["status"] == "success"
    assert result["provider"] == "local"
    assert "今天市场概览" in result["final_response"]
    assert "上证指数" in result["final_response"]
    assert "半导体" in result["final_response"]


async def test_agent_graph_routes_gold_price_without_symbol() -> None:
    graph = LifeAgentGraph(FakeLLM(), commodity_service=FakeCommodityService())

    result = await graph.ainvoke({"raw_message": "今日金价", "user_id": 1})

    assert result["intent"] == "commodity_quote"
    assert result["planner"]["tool_name"] == "commodity_quote"
    assert result["tool_result"]["tool"] == "commodity_quote"
    assert result["tool_result"]["status"] == "success"
    assert "COMEX 黄金期货" in result["final_response"]
    assert "美元/盎司" in result["final_response"]


async def test_agent_graph_passes_raw_commodity_message_to_tool() -> None:
    service = FakeCommodityService()
    graph = LifeAgentGraph(FakeLLM(), commodity_service=service)

    result = await graph.ainvoke({"raw_message": "黄金多少钱一克", "user_id": 1})

    assert result["planner"]["arguments"] == {"query": "黄金"}
    assert service.last_query == "黄金多少钱一克"
    assert result["tool_result"]["status"] == "success"


async def test_agent_graph_routes_external_question_to_web_search() -> None:
    graph = LifeAgentGraph(FakeLLM(), web_search_service=FakeWebSearchService())

    result = await graph.ainvoke({"raw_message": "搜索一下 LangGraph 最新资料", "user_id": 1})

    assert result["intent"] == "web_search"
    assert result["planner"]["tool_name"] == "web_search"
    assert result["tool_result"]["tool"] == "web_search"
    assert result["tool_result"]["status"] == "success"
    assert result["tool_result"]["items"][0]["link"] == "https://example.com/search-result"


async def test_agent_graph_routes_general_qa_without_tool() -> None:
    graph = LifeAgentGraph(FakeLLM())

    result = await graph.ainvoke({"raw_message": "怎么安排今天的工作？"})

    assert result["intent"] == "general_qa"
    assert result["planner_action"] == "final_answer"
    assert result["llm_metrics"] == {
        "llm_calls": 2,
        "llm_latency_ms": 4,
        "input_tokens": 20,
        "output_tokens": 5,
        "total_tokens": 25,
        "estimated_cost_usd": 0,
    }
    assert result.get("tool_result") is None
    assert result["final_response"] == "图回复正常"


def test_conversation_history_is_sent_as_bounded_chat_messages() -> None:
    messages = _conversation_messages(
        {
            "context": {
                "conversation_history": [
                    {"role": "user", "content": "a" * 10},
                    {"role": "assistant", "content": "b" * 10},
                    {"role": "user", "content": "c" * 10},
                ]
            }
        },
        character_budget=15,
    )

    assert [(item.role, item.content) for item in messages] == [("user", "c" * 10)]


def test_planner_history_keeps_entities_and_respects_budget() -> None:
    history = [
        {"role": "assistant", "content": "old" * 10, "related_entities": []},
        {
            "role": "assistant",
            "content": "请选择提醒",
            "related_entities": [{"type": "reminder", "id": 9}],
        },
    ]

    bounded = _bounded_history(history, character_budget=6)

    assert bounded == [
        {
            "role": "assistant",
            "content": "请选择提醒",
            "related_entities": [{"type": "reminder", "id": 9}],
        }
    ]


async def test_agent_graph_can_chain_multiple_tools() -> None:
    class ChainedToolLLM:
        async def chat(self, messages, *args, **kwargs) -> LLMResponse:
            if "工具规划器" not in messages[0].content:
                return LLMResponse(
                    content="市场和板块都已查询。",
                    model="fake-model",
                    provider="fake",
                    latency_ms=1,
                    finish_reason="stop",
                    input_tokens=30,
                    output_tokens=10,
                    total_tokens=40,
                )
            payload = json.loads(messages[-1].content)
            step = len(payload.get("tool_trace") or [])
            if step == 0:
                action, tool_name, arguments = (
                    "call_tool",
                    "market_quote",
                    {"query": "上证指数", "market": "auto"},
                )
            elif step == 1:
                action, tool_name, arguments = (
                    "call_tool",
                    "market_hotspots",
                    {"market": "A股", "limit": 5},
                )
            else:
                action, tool_name, arguments = "final_answer", None, {}
            return LLMResponse(
                content=json.dumps(
                    {
                        "action": action,
                        "tool_name": tool_name,
                        "arguments": arguments,
                        "domain": "market",
                        "confidence": 0.99,
                        "reason": "多步查询测试",
                        "question": None,
                    },
                    ensure_ascii=False,
                ),
                model="fake-model",
                provider="fake",
                latency_ms=1,
                finish_reason="stop",
                input_tokens=20,
                output_tokens=5,
                total_tokens=25,
            )

    result = await LifeAgentGraph(
        ChainedToolLLM(), market_service=FakeMarketService()
    ).ainvoke({"raw_message": "查上证指数和热门板块", "user_id": 1})

    assert [item["tool_name"] for item in result["tool_trace"]] == [
        "market_quote",
        "market_hotspots",
    ]
    assert result["planner_action"] == "final_answer"
    assert result["llm_metrics"] == {
        "llm_calls": 4,
        "llm_latency_ms": 4,
        "input_tokens": 90,
        "output_tokens": 25,
        "total_tokens": 115,
        "estimated_cost_usd": 0,
    }


async def test_agent_graph_does_not_repeat_identical_tool_call() -> None:
    graph = LifeAgentGraph(RepeatToolLLM(), market_service=FakeMarketService())

    result = await graph.ainvoke({"raw_message": "查一下上证指数", "user_id": 1})

    assert [item["tool_name"] for item in result["tool_trace"]] == ["market_quote"]


async def test_agent_graph_handles_empty_message_locally() -> None:
    graph = LifeAgentGraph(FakeLLM())

    result = await graph.ainvoke({"raw_message": "   "})

    assert result["intent"] == "unknown"
    assert result["provider"] == "local"
    assert "有效内容" in result["final_response"]


async def test_streaming_graph_only_publishes_final_answer():
    from app.services.llm.streaming import text_sink

    class StreamingLLM(FakeLLM):
        async def chat_stream(self, messages, **kwargs):
            assert "工具规划器" not in messages[0].content
            await text_sink.get()("最终")
            await text_sink.get()("回答")
            return LLMResponse(
                content="最终回答", model="fake", provider="fake", latency_ms=1,
            )

    deltas = []

    async def capture(delta):
        deltas.append(delta)

    token = text_sink.set(capture)
    try:
        result = await LifeAgentGraph(StreamingLLM()).ainvoke({"raw_message": "你好"})
    finally:
        text_sink.reset(token)
    assert result["final_response"] == "最终回答"
    assert deltas == ["最终", "回答"]


async def test_final_answer_budget_covers_reasoning_before_visible_text():
    from app.services.llm.streaming import text_sink

    class ReasoningLLM(FakeLLM):
        async def chat_stream(self, messages, **kwargs):
            # Production exhausted 512 tokens before producing any answer content.
            exhausted = kwargs['max_tokens'] <= 512
            content = '' if exhausted else '可以乘船游湖，也可以沿湖步行。'
            if content:
                await text_sink.get()(content)
            return LLMResponse(
                content=content, model='fake', provider='fake', latency_ms=1,
                finish_reason='length' if exhausted else 'stop',
            )

    deltas = []

    async def capture(delta):
        deltas.append(delta)

    token = text_sink.set(capture)
    try:
        result = await LifeAgentGraph(ReasoningLLM()).ainvoke(
            {'raw_message': '雁栖湖有哪些值得游玩的项目'},
        )
    finally:
        text_sink.reset(token)
    assert result['final_response'].strip()
    assert ''.join(deltas) == result['final_response']
