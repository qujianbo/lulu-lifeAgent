"""Run the selected weather call through LangGraph's tool dispatcher."""

from typing import Any

from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import StructuredTool
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, ToolRuntime

from app.agent.tools.base import AgentTool, ToolContext, ToolResult
from app.agent.tools.governance import ToolGovernance


def build_weather_executor(tool: AgentTool, governance: ToolGovernance):
    async def execute(runtime: ToolRuntime[ToolContext], **arguments: Any):
        validated = tool.args_model.model_validate(arguments)
        result = await governance.execute(tool, validated, runtime.context)
        return result.content, result

    weather = StructuredTool.from_function(
        coroutine=execute,
        name=tool.name,
        description=tool.description,
        args_schema=tool.args_model,
        response_format="content_and_artifact",
    )
    graph = StateGraph(MessagesState, context_schema=ToolContext)
    graph.add_node("tools", ToolNode([weather], handle_tool_errors=False))
    graph.add_edge(START, "tools")
    return graph.compile()


async def execute_weather(executor, arguments: dict, context: ToolContext) -> ToolResult:

    call = {"name": "weather_query", "args": arguments, "id": "weather_query"}
    state = await executor.ainvoke(
        {"messages": [AIMessage(content="", tool_calls=[call])]},
        context=context,
    )
    message: ToolMessage = state["messages"][-1]
    return message.artifact
