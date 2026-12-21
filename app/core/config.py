"""Application configuration loaded from environment variables."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Typed runtime settings sourced from environment and `.env`."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    DATABASE_URL: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/tomato"
    REDIS_URL: str = "redis://localhost:6379/0"

    JWT_SECRET: str = "change_me_in_production_super_secret"
    JWT_ALGORITHM: str = "HS256"
    JWT_EXPIRE_MINUTES: int = 1440

    PAYMENT_WEBHOOK_SECRET: str = "whsec_aiopen_r2_test"
    WEBHOOK_TOLERANCE_SECONDS: int = 300

    ENABLE_EVAL_HOOKS: bool = True
    RUN_WORKERS_IN_PROCESS: bool = True

    OFFER_TIMEOUT_SECONDS: int = 30
    RIDER_OFFLINE_SECONDS: int = 60

    RATE_LIMIT_ENABLED: bool = True
    RATE_LIMIT_DEFAULT_PER_MIN: int = 300
    RATE_LIMIT_LOCATION_PER_MIN: int = 1200

    LLM_API_KEY: str = ""
    LLM_BASE_URL: str = "https://generativelanguage.googleapis.com/v1beta/openai"
    LLM_MODEL: str = "gemini-2.5-flash"

    # Database pool tuning for concurrent dispatch bursts (300 orders / 100 riders)
    DB_POOL_SIZE: int = 20
    DB_MAX_OVERFLOW: int = 30
    DB_ECHO: bool = False


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the cached singleton Settings instance."""
    return Settings()


settings = get_settings()
