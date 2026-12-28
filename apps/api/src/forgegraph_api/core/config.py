from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "ForgeGraph API"
    app_version: str = "0.1.0"
    environment: str = "development"
    debug: bool = False
    api_v1_prefix: str = "/api/v1"

    database_url: str
    jwt_secret_key: str
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    refresh_token_expire_days: int = 7

    github_client_id: str
    github_client_secret: str
    github_redirect_uri: str
    github_token_encryption_key: str

    redis_url: str = "redis://localhost:6379/0"

    # LLM provider selection
    llm_provider: str = "cohere"
    llm_model: str = "gemini/gemini-2.5-flash"
    llm_fallback_providers: str = "gemini,groq,vaaya,runcrate"

    # Cohere
    cohere_api_key: SecretStr | None = None
    cohere_api_base: str = (
        "https://api.cohere.ai/compatibility/v1"
    )
    cohere_model: str = "command-a-plus-05-2026"

    # Gemini
    gemini_api_key: SecretStr | None = None
    openrouter_api_key: SecretStr | None = None
    openrouter_model: str = "nvidia/nemotron-3.5-lightning:free"
    openrouter_api_base: str = "https://openrouter.ai/api/v1"
    # Groq
    groq_api_key: SecretStr | None = None
    groq_model: str = "groq/openai/gpt-oss-120b"

    # Vaaya
    vaaya_api_key: SecretStr | None = None
    vaaya_api_base: str = "https://vaaya.ai/api/llm/v1"
    vaaya_model: str = "vaaya/free"

    # Runcrate
    runcrate_api_key: SecretStr | None = None
    runcrate_api_base: str = "https://api.runcrate.ai/v1"
    runcrate_model: str = "deepseek-ai/DeepSeek-V4.1-Flash"

    # LLM generation settings
    llm_temperature: float = 0.2
    llm_max_tokens: int = 4096
    llm_timeout_seconds: int = 120

    # Agent execution limits
    execution_timeout_seconds: int = Field(
        default=300,
        ge=1,
        le=3600,
    )

    # Docker sandbox resource limits
    sandbox_image: str = "forgegraph-sandbox-python:2026.12"
    sandbox_memory_limit: str = "512m"
    sandbox_nano_cpus: int = Field(
        default=1_000_000_000,
        gt=0,
    )
    sandbox_pids_limit: int = Field(
        default=128,
        gt=0,
    )
    sandbox_tmpfs_size: str = "64m"

    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[3] / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )
    llm_planning_max_tokens: int = Field(
        default=8192,
        ge=1024,
        le=8192,
    )

settings = Settings()