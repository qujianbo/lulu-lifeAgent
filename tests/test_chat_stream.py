import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest

import app.api.beta as beta_module
import app.services.llm.deepseek as deepseek_module
from app.api.beta import require_beta_user
from app.api.chat_stream import chat_events
from app.config import Settings, get_settings
from app.main import app
from app.services.llm.deepseek import DeepSeekProvider, DeepSeekProviderError
from app.services.llm.streaming import text_sink
from app.services.llm.types import LLMMessage


async def test_delta_arrives_before_run_finishes_and_done_follows_save():
    release = asyncio.Event()
    saved = False

    async def run():
        nonlocal saved
        await text_sink.get()("你好\n世界")
        await release.wait()
        saved = True
        return {"content": "你好\n世界", "session_id": "s1"}

    stream = chat_events(run)
    assert "event: status" in await anext(stream)
    delta = await asyncio.wait_for(anext(stream), timeout=1)
    assert json.loads(delta.split("data: ")[1])["content"] == "你好\n世界"
    assert not saved
    release.set()
    assert "event: done" in await anext(stream)
    assert saved
    await stream.aclose()
    assert text_sink.get() is None


async def test_disconnect_cancels_producer_and_heartbeat_keeps_idle_stream_alive():
    stopped = asyncio.Event()

    async def run():
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    stream = chat_events(run, heartbeat_seconds=0.01)
    await anext(stream)
    assert await anext(stream) == ": heartbeat\n\n"
    await stream.aclose()
    assert stopped.is_set()


async def test_direct_answer_and_sanitized_stream_error():
    async def direct():
        return {"content": "提醒已创建"}

    events = [event async for event in chat_events(direct)]
    assert [e.splitlines()[0] for e in events] == [
        "event: status", "event: delta", "event: done",
    ]

    async def fail():
        raise RuntimeError("private credential")

    events = [event async for event in chat_events(fail)]
    assert "event: error" in events[-1]
    assert "private credential" not in "".join(events)
    assert not any("event: done" in e for e in events)


@pytest.mark.parametrize("complete", [True, False])
async def test_provider_streams_usage_without_retrying_partial_output(monkeypatch, complete):
    calls = 0

    async def handler(request):
        nonlocal calls
        calls += 1
        assert json.loads(request.content)["stream"] is True
        chunks = [
            {"model": "test", "choices": [{"delta": {"content": "你"}}]},
            {"choices": [{"delta": {"content": "好"}, "finish_reason": "stop"}]},
            {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 2}},
        ]
        content = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks)
        if complete:
            content += "data: [DONE]\n\n"
        return httpx.Response(200, text=content)

    transport = httpx.MockTransport(handler)
    original = httpx.AsyncClient
    monkeypatch.setattr(deepseek_module.httpx, "AsyncClient", lambda **kw: original(
        transport=transport, **kw,
    ))
    provider = DeepSeekProvider(Settings(
        deepseek_api_key="test", llm_gateway_enabled=False,
        llm_max_attempts=3, llm_retry_base_seconds=0, _env_file=None,
    ))
    deltas = []

    async def capture(value):
        deltas.append(value)

    token = text_sink.set(capture)
    try:
        if complete:
            result = await provider.chat_stream([LLMMessage(role="user", content="hi")])
            assert result.content == "你好"
            assert result.total_tokens == 12
        else:
            with pytest.raises(DeepSeekProviderError, match="interrupted"):
                await provider.chat_stream([LLMMessage(role="user", content="hi")])
        assert deltas == ["你", "好"]
        assert calls == 1
    finally:
        text_sink.reset(token)


async def test_stream_endpoint_auth_and_owns_session(monkeypatch):
    opened = False
    closed = False

    @asynccontextmanager
    async def factory():
        nonlocal opened, closed
        opened = True
        try:
            yield "owned-session"
        finally:
            closed = True

    async def fake_chat(**kwargs):
        assert kwargs["session"] == "owned-session"
        assert opened and not closed
        await text_sink.get()("hello")
        return SimpleNamespace(model_dump=lambda **kw: {"content": "hello", "session_id": "s1"})

    monkeypatch.setattr(beta_module, "get_shared_session_factory", lambda url: factory)
    monkeypatch.setattr(beta_module, "beta_chat", fake_chat)
    app.dependency_overrides[get_settings] = lambda: Settings(database_url=None, _env_file=None)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test",
        ) as c:
            denied = await c.post("/api/beta/chat/stream", json={"message": "hi"})
            assert denied.status_code == 503
            assert not opened
            app.dependency_overrides[require_beta_user] = lambda: SimpleNamespace(user_id=1)
            invalid = await c.post("/api/beta/chat/stream", json={"message": ""})
            assert invalid.status_code == 422
            result = await c.post("/api/beta/chat/stream", json={"message": "hi"})
            assert result.status_code == 200
            assert result.headers["content-type"].startswith("text/event-stream")
            assert result.headers["x-accel-buffering"] == "no"
            assert "event: delta" in result.text
            assert "event: done" in result.text
            assert closed
    finally:
        app.dependency_overrides.clear()


@pytest.mark.parametrize('finish_reason,content', [('length', ''), ('stop', '  \n'),
                                                 ('length', '部分回答')])
async def test_invalid_final_stream_never_completes_successfully(
    monkeypatch, finish_reason, content,
):
    """Replay the production failure: budget exhausted without a visible answer."""
    async def handler(request):
        chunks = [
            {'choices': [{'delta': {'reasoning_content': 'internal'}, 'finish_reason': None}]},
            {'choices': [{'delta': {'content': content}, 'finish_reason': finish_reason}]},
            {'choices': [], 'usage': {'completion_tokens': 512}},
        ]
        body = ''.join(f'data: {json.dumps(chunk)}\n\n' for chunk in chunks)
        return httpx.Response(200, text=body + 'data: [DONE]\n\n')

    original = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(deepseek_module.httpx, 'AsyncClient', lambda **kw: original(
        transport=transport, **kw,
    ))
    provider = DeepSeekProvider(Settings(
        deepseek_api_key='test', llm_gateway_enabled=False, _env_file=None,
    ))

    async def run():
        response = await provider.chat_stream([LLMMessage(role='user', content='雁栖湖游玩项目')])
        return {'content': response.content}

    events = [event async for event in chat_events(run)]
    assert any('event: error' in event for event in events)
    assert not any('event: done' in event for event in events)
    assert 'internal' not in ''.join(events)


async def test_progress_events_are_forwarded_and_sink_reset():
    from app.agent.progress import emit_progress, progress_sink

    async def run():
        await emit_progress(
            {
                "kind": "tool",
                "scope": "outer",
                "id": "outer-0",
                "label": "查询天气",
                "status": "running",
            }
        )
        return {"content": "ok", "session_id": "s1"}

    stream = chat_events(run)
    assert "event: status" in await anext(stream)
    progress = await anext(stream)
    assert "event: progress" in progress
    assert json.loads(progress.split("data: ")[1])["label"] == "查询天气"
    assert "event: delta" in await anext(stream)
    assert "event: done" in await anext(stream)
    await stream.aclose()
    assert progress_sink.get() is None
