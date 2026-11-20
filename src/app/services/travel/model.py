"""LangChain model factory for the DeepSeek-powered travel sub-agent.

This is the only module that imports a vendor-specific LangChain integration.
Swapping to ChatOpenAI or a local adapter only touches this function.
"""

from langchain_core.language_models import BaseChatModel

from app.config import DEFAULT_DEEPSEEK_MODEL, Settings


def build_travel_model(settings: Settings) -> BaseChatModel:
    from langchain_deepseek import ChatDeepSeek

    if not settings.deepseek_api_key:
        raise RuntimeError("DEEPSEEK_API_KEY is required for travel planning")
    base_url = settings.deepseek_base_url.rstrip("/").removesuffix("/v1") + "/v1"
    return ChatDeepSeek(
        model=settings.travel_model or settings.deepseek_model or DEFAULT_DEEPSEEK_MODEL,
        api_key=settings.deepseek_api_key,
        api_base=base_url,
        temperature=0.3,
        max_tokens=settings.travel_llm_max_tokens,
        timeout=60,
        max_retries=1,
        streaming=False,
    )
