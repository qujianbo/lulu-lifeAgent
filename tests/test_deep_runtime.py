from langchain_core.messages import AIMessage, ToolMessage
from test_travel_agent import ScriptedModel

from app.agent.deep_runtime import DeepAgentRuntime
from app.agent.graph import LifeAgentGraph
from app.agent.progress import progress_sink
from app.agent.tools.base import AgentTool, ToolResult
from app.agent.tools.builtin import WebSearchArgs
from app.config import Settings
from app.services.llm.deepseek import DeepSeekProvider


def call(name, arguments, call_id):
    return AIMessage(content="", tool_calls=[{"name": name, "args": arguments, "id": call_id}])


async def test_deep_agent_can_plan_recover_and_deliver(monkeypatch):
    observed = []
    delivered = []

    async def collect(event):
        delivered.append(event)

    async def search(args, context):
        assert context.user_id == 19
        observed.append(args.query)
        if args.query == "户外场地":
            return ToolResult(
                "web_search",
                "failed",
                "来源不可用",
                {"tool": "web_search", "status": "failed", "message": "来源不可用"},
            )
        return ToolResult(
            "web_search",
            "success",
            "室内展馆 180 元",
            {"tool": "web_search", "status": "success", "message": "室内展馆 180 元"},
        )

    graph = LifeAgentGraph(DeepSeekProvider(Settings()))
    monkeypatch.setitem(
        graph.tool_registry._tools,
        "web_search",
        AgentTool("web_search", "查活动信息", WebSearchArgs, search),
    )

    class CheckingModel(ScriptedModel):
        def bind_tools(self, tools, **kwargs):
            assert all(getattr(tool, "name", "") != "todo_create" for tool in tools)
            return self

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            if len(self.responses) in (1, 2):
                assert isinstance(messages[-1], ToolMessage)
                expected = "来源不可用" if len(self.responses) == 2 else "室内展馆 180 元"
                assert expected in messages[-1].text
            return super()._generate(messages, stop, run_manager, **kwargs)

    model = CheckingModel(
        responses=[
            call(
                "write_todos", {"todos": [{"content": "核对活动", "status": "in_progress"}]}, "plan"
            ),
            call("web_search", {"query": "户外场地"}, "outside"),
            call("web_search", {"query": "室内展馆"}, "inside"),
            AIMessage(content="建议选择室内展馆，费用 180 元，符合 300 元预算。"),
        ]
    )
    token = progress_sink.set(collect)
    try:
        result = await DeepAgentRuntime(graph, model=model).ainvoke(
            {
                "raw_message": "帮我查两种亲子活动，预算300元，资料不齐就换一个方案。",
                "user_id": 19,
            }
        )
    finally:
        progress_sink.reset(token)

    assert observed == ["户外场地", "室内展馆"]
    assert [step["status"] for step in result["tool_trace"]] == ["failed", "success"]
    assert "180 元" in result["final_response"]
    assert result["llm_metrics"]["llm_calls"] == 4
    assert any(event["kind"] == "todos" for event in delivered)
