"""Request-scoped output sink; only the final composer publishes model text."""

from collections.abc import Awaitable, Callable
from contextvars import ContextVar

TextSink = Callable[[str], Awaitable[None]]
text_sink: ContextVar[TextSink | None] = ContextVar("chat_text_sink", default=None)
