from functools import lru_cache
from typing import Literal

from pydantic import Field, HttpUrl, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_DEEPSEEK_MODEL = "deepseek-flash"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "life-agent"
    app_env: Literal["local", "test", "prod"] = "local"
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    log_level: str = "INFO"
    log_dir: str = "logs"
    log_max_bytes: int = Field(default=20 * 1024 * 1024, ge=1024)
    log_retention: str = "10 days"
    scheduler_poll_seconds: int = 30

    public_base_url: HttpUrl | None = None

    database_url: str | None = None
    redis_url: str | None = None

    deep_agent_enabled: bool = False
    llm_provider: str = "deepseek"
    llm_gateway_enabled: bool = False
    llm_gateway_base_url: str = "http://litellm:4000"
    llm_gateway_api_key: str | None = Field(default=None, repr=False)
    llm_gateway_model: str = "life-agent-default"
    deepseek_api_key: str | None = None
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str | None = DEFAULT_DEEPSEEK_MODEL
    llm_timeout_seconds: int = 30
    llm_max_attempts: int = Field(default=3, ge=1, le=10)
    llm_retry_base_seconds: float = Field(default=0.5, ge=0)
    llm_retry_max_seconds: float = Field(default=8.0, ge=0)
    life_advice_enabled: bool = True
    life_advice_index_path: str | None = None
    life_advice_top_k: int = Field(default=5, ge=1, le=10)
    life_advice_context_chars: int = Field(default=8000, ge=500, le=32000)
    travel_enabled: bool = True
    travel_model: str | None = None
    travel_max_days: int = Field(default=7, ge=1, le=10)
    travel_llm_max_tokens: int = Field(default=6000, ge=1024, le=16000)
    travel_max_plan_chars: int = Field(default=4000, ge=1000, le=12000)
    travel_max_model_calls: int = Field(default=8, ge=3, le=16)
    travel_web_search_enabled: bool = False
    travel_agent_timeout_seconds: int = Field(default=120, ge=30, le=300)
    skills_enabled: bool = False
    skills_directories: str = "skills"
    skills_max_loaded: int = Field(default=3, ge=1, le=20)
    skills_character_budget: int = Field(default=12000, ge=1, le=100000)
    tool_timeout_seconds: float = Field(default=10, gt=0)
    tool_max_attempts: int = Field(default=2, ge=1, le=5)
    tool_concurrency_limit: int = Field(default=10, ge=1)
    deepseek_input_cost_per_million_usd: float = Field(default=0, ge=0)
    deepseek_output_cost_per_million_usd: float = Field(default=0, ge=0)

    wechat_app_id: str | None = None
    wechat_app_secret: str | None = None
    wechat_token: str | None = None
    wechat_encoding_aes_key: str | None = None

    admin_token: str | None = Field(default=None, repr=False)
    briefing_rss_urls: str | None = None
    briefing_rss_timeout_seconds: int = 8

    web_search_provider: Literal["tavily", "google"] = "tavily"
    web_search_timeout_seconds: int = 8
    tavily_api_key: str | None = None
    google_search_api_key: str | None = None
    google_search_cx: str | None = None

    smtp_host: str | None = None
    smtp_port: int = 465
    smtp_username: str | None = None
    smtp_password: str | None = Field(default=None, repr=False)
    smtp_from_email: str | None = None
    smtp_from_name: str = "生活管家 Agent"
    smtp_use_ssl: bool = True
    smtp_use_starttls: bool = False
    email_enabled: bool = False
    email_default_daily_briefing_time: str = "09:00"
    email_max_retries: int = 3

    memory_provider: Literal["mem0"] = "mem0"
    memory_enabled: bool = False
    memory_write_enabled: bool = False
    memory_search_top_k: int = 5
    memory_timeout_seconds: int = 8

    langsmith_enabled: bool = False
    langsmith_api_key: str | None = Field(default=None, repr=False)
    langsmith_endpoint: str = "https://api.smith.langchain.com"
    langsmith_project: str = "life-agent-local"
    langsmith_agent_version: str | None = None
    langsmith_user_hash_salt: str | None = Field(default=None, repr=False)
    langsmith_judge_sample_rate: float = Field(default=0.1, ge=0, le=1)

    mem0_llm_provider: str = "deepseek"
    mem0_llm_model: str = DEFAULT_DEEPSEEK_MODEL
    mem0_llm_base_url: str = "https://api.deepseek.com"
    mem0_llm_api_key: str | None = Field(default=None, repr=False)
    mem0_embedder_provider: str | None = None
    mem0_embedder_model: str | None = None
    mem0_embedder_api_key: str | None = Field(default=None, repr=False)
    mem0_embedding_dims: int | None = None

    qdrant_host: str = "qdrant"
    qdrant_port: int = 6333
    qdrant_collection: str = "life_agent_memories"
    qdrant_distance: str = "Cosine"

    @field_validator("public_base_url", "mem0_embedding_dims", mode="before")
    @classmethod
    def empty_optional_config_to_none(cls, value: str | None) -> str | None:
        if value == "":
            return None
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()
