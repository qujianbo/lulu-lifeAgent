import json
import time
from typing import Any

import httpx

from app.config import DEFAULT_DEEPSEEK_MODEL, Settings
from app.services.llm.around import around_llm_call
from app.services.llm.streaming import text_sink
from app.services.llm.types import LLMMessage, LLMResponse, LLMToolCall


class DeepSeekProviderError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable


class DeepSeekProvider:
    def __init__(self, settings: Settings) -> None:
        self.api_key = (
            settings.llm_gateway_api_key
            if settings.llm_gateway_enabled
            else settings.deepseek_api_key
        )
        self.base_url = (
            settings.llm_gateway_base_url
            if settings.llm_gateway_enabled
            else settings.deepseek_base_url
        ).rstrip("/")
        self.model = (
            settings.llm_gateway_model
            if settings.llm_gateway_enabled
            else settings.deepseek_model or DEFAULT_DEEPSEEK_MODEL
        )
        self.timeout = settings.llm_timeout_seconds
        self.provider_name = "litellm" if settings.llm_gateway_enabled else "deepseek"
        # LiteLLM owns retries/fallbacks when enabled; avoid multiplying attempts here.
        self.max_attempts = 1 if settings.llm_gateway_enabled else settings.llm_max_attempts
        self.retry_base_seconds = settings.llm_retry_base_seconds
        self.retry_max_seconds = settings.llm_retry_max_seconds
        self.input_cost_per_million_usd = settings.deepseek_input_cost_per_million_usd
        self.output_cost_per_million_usd = settings.deepseek_output_cost_per_million_usd

    @around_llm_call
    async def chat(
        self,
        messages: list[LLMMessage],
        *,
        temperature: float = 0.2,
        max_tokens: int = 1024,
        json_mode: bool = False,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
    ) -> LLMResponse:
        # Keep provider code isolated so later model fallback can be added cleanly.
        if not self.api_key:
            raise DeepSeekProviderError("DeepSeek API key is not configured")
        start = time.perf_counter()
        payload = {
            "model": self.model,
            "messages": [{"role": item.role, "content": item.content} for item in messages],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = tool_choice or "auto"
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.post(
                f"{self.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self.api_key}"},
                json=payload,
            )
        latency_ms = round((time.perf_counter() - start) * 1000)
        if not response.is_success:
            raise DeepSeekProviderError(
                f"DeepSeek request failed with status {response.status_code}",
                status_code=response.status_code,
                retryable=response.status_code in {408, 409, 429}
                or response.status_code >= 500,
            )

        data = response.json()
        try:
            choice = data["choices"][0]
            message = choice["message"]
            content = message.get("content")
        except (KeyError, IndexError, TypeError) as exc:
            raise DeepSeekProviderError("DeepSeek response format is invalid") from exc

        usage = data.get("usage") or {}
        input_tokens = _non_negative_int(usage.get("prompt_tokens"))
        output_tokens = _non_negative_int(usage.get("completion_tokens"))
        total_tokens = _non_negative_int(usage.get("total_tokens"))
        if total_tokens == 0:
            total_tokens = input_tokens + output_tokens
        estimated_cost_usd = (
            input_tokens * self.input_cost_per_million_usd
            + output_tokens * self.output_cost_per_million_usd
        ) / 1_000_000
        tool_calls = tuple(
            LLMToolCall(
                id=str(item.get("id") or ""),
                name=str((item.get("function") or {}).get("name") or ""),
                arguments=str((item.get("function") or {}).get("arguments") or "{}"),
            )
            for item in (message.get("tool_calls") or [])
            if item.get("type") == "function"
        )

        return LLMResponse(
            content=str(content or ""),
            model=str(data.get("model") or self.model),
            provider=self.provider_name,
            latency_ms=latency_ms,
            finish_reason=choice.get("finish_reason"),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
            estimated_cost_usd=estimated_cost_usd,
            tool_calls=tool_calls,
        )


    @around_llm_call
    async def chat_stream(
        self,
        messages: list[LLMMessage],
        *,
        temperature: float = 0.2,
        max_tokens: int = 1024,
    ) -> LLMResponse:
        """Stream final-answer deltas and retain the complete response for persistence."""
        if not self.api_key:
            raise DeepSeekProviderError("DeepSeek API key is not configured")
        started = time.perf_counter()
        sink = text_sink.get()
        parts: list[str] = []
        usage: dict[str, Any] = {}
        model = self.model
        finish_reason = None
        completed = False
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                async with client.stream(
                    "POST",
                    f"{self.base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    json={
                        "model": self.model,
                        "messages": [{"role": m.role, "content": m.content} for m in messages],
                        "temperature": temperature,
                        "max_tokens": max_tokens,
                        "stream": True,
                        "stream_options": {"include_usage": True},
                    },
                ) as response:
                    if not response.is_success:
                        raise DeepSeekProviderError(
                            f"DeepSeek request failed with status {response.status_code}",
                            status_code=response.status_code,
                            retryable=response.status_code in {408, 409, 429}
                            or response.status_code >= 500,
                        )
                    async for line in response.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        raw = line[5:].strip()
                        if raw == "[DONE]":
                            completed = True
                            break
                        if not raw:
                            continue
                        data = json.loads(raw)
                        if data.get("error"):
                            raise DeepSeekProviderError("Model stream returned an error")
                        model = data.get("model") or model
                        usage = data.get("usage") or usage
                        for choice in data.get("choices") or []:
                            if choice.get("index", 0) != 0:
                                continue
                            delta = (choice.get("delta") or {}).get("content")
                            finish_reason = choice.get("finish_reason") or finish_reason
                            if delta:
                                parts.append(delta)
                                if sink is not None:
                                    await sink(delta)
                    if not completed:
                        raise DeepSeekProviderError("Model stream ended before completion")
                    if finish_reason == "length":
                        raise DeepSeekProviderError("Model answer exceeded token budget")
                    if not "".join(parts).strip():
                        raise DeepSeekProviderError("Model returned an empty answer")
        except Exception as exc:
            # Retrying after visible output would duplicate text and possibly side effects.
            if parts:
                raise DeepSeekProviderError("Model stream interrupted", retryable=False) from exc
            raise
        input_tokens = _non_negative_int(usage.get("prompt_tokens"))
        output_tokens = _non_negative_int(usage.get("completion_tokens"))
        return LLMResponse(
            content="".join(parts),
            model=model,
            provider=self.provider_name,
            latency_ms=round((time.perf_counter() - started) * 1000),
            finish_reason=finish_reason,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=(
                _non_negative_int(usage.get("total_tokens")) or input_tokens + output_tokens
            ),
            estimated_cost_usd=(
                input_tokens * self.input_cost_per_million_usd
                + output_tokens * self.output_cost_per_million_usd
            ) / 1_000_000,
        )


def _non_negative_int(value: object) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0
