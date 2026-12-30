from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Environment
    app_env: str = "development"
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    public_api_url: str = "http://localhost:8000"
    cors_origins: str = "http://localhost:3000,http://localhost:5173"

    # Database (PostgreSQL + pgvector)
    database_url: str = (
        "postgresql+psycopg://salespilot:salespilot_dev_password@localhost:5432/salespilot"
    )

    # Auth
    jwt_secret_key: str = "dev-only-insecure-secret-change-in-production-32bytes"
    jwt_algorithm: str = "HS256"
    jwt_access_token_expire_minutes: int = 720
    demo_user_email: str = "ananya@salespilot.io"
    demo_user_password: str = "SalesPilotDemo2026!"

    # AI Inference (Cerebras Cloud SDK)
    cerebras_api_key: str = ""
    cerebras_model: str = "qwen-3.8-27b"
    ai_request_timeout_seconds: float = 15.0
    ai_max_retries: int = 2
    # Approximate Cerebras pricing per 1M tokens for cost estimation logging
    cerebras_input_cost_per_1m_usd: float = 0.60
    cerebras_output_cost_per_1m_usd: float = 0.60

    # Optional external embedding API (defaults to built-in 384-dim pgvector vectorizer)
    embedding_api_key: str = ""
    embedding_api_base_url: str = "https://api.openai.com/v1"
    embedding_model: str = "text-embedding-3-small"
    embedding_dim: int = 384

    # Seed & MCP defaults
    auto_seed: bool = True
    default_mcp_token_seed: str = "sp_mcp_demo_7a94c2e1f8b04d6a93e21c5b8f4d9f4a"

    @field_validator("database_url", mode="before")
    @classmethod
    def normalize_database_url(cls, value: str) -> str:
        """Normalize Railway/Heroku postgres:// URLs to SQLAlchemy psycopg3 driver."""
        if not isinstance(value, str):
            return value
        if value.startswith("postgres://"):
            return "postgresql+psycopg://" + value[len("postgres://") :]
        if value.startswith("postgresql://"):
            return "postgresql+psycopg://" + value[len("postgresql://") :]
        return value

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def is_postgres(self) -> bool:
        return self.database_url.startswith("postgresql")


@lru_cache
def get_settings() -> Settings:
    return Settings()
