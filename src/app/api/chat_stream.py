"""SSE framing, bounded backpressure, heartbeat and disconnect cleanup."""

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import suppress
from typing import Any

from app.agent.progress import progress_sink
from app.services.llm.streaming import text_sink

logger = logging.getLogger(__name__)


def encode_event(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


async def chat_events(
    run: Callable[[], Awaitable[dict[str, Any]]], *, heartbeat_seconds: float = 15,
) -> AsyncIterator[str]:
    queue: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue(maxsize=256)
    emitted = False

    async def publish(content: str) -> None:
        nonlocal emitted
        emitted = True
        await queue.put(("delta", {"content": content}))

    async def publish_progress(payload: dict[str, Any]) -> None:
        await queue.put(("progress", payload))

    async def produce() -> None:
        token = text_sink.set(publish)
        progress_token = progress_sink.set(publish_progress)
        try:
            result = await run()
            if not str(result.get("content") or "").strip():
                raise ValueError("Chat completed without a visible answer")
            if not emitted and result.get("content"):
                await publish(result["content"])
            await queue.put(("done", result))
        except Exception:
            logger.exception("chat_stream_failed")
            await queue.put(("error", {"message": "回答未完成，请检查会话记录后重试。"}))
        finally:
            text_sink.reset(token)
            progress_sink.reset(progress_token)

    task = asyncio.create_task(produce())
    try:
        yield encode_event("status", {"message": "正在思考与处理…"})
        while True:
            try:
                event, data = await asyncio.wait_for(queue.get(), timeout=heartbeat_seconds)
            except TimeoutError:
                yield ": heartbeat\n\n"
                continue
            yield encode_event(event, data)
            if event in {"done", "error"}:
                break
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
