"""Application settings loaded from environment variables (see docs/deployment.md)."""

from enum import StrEnum
from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_MAX_REQUEST_SIZE = 1_048_576  # 1 MiB starting value; see assumptions #9
DEFAULT_RETRY_LIMIT = 8  # provisional default; per-endpoint override arrives in T013
DEFAULT_DELIVERY_TIMEOUT_SECONDS = 10.0
MIN_SECRET_KEY_LENGTH = 32
PLACEHOLDER_MARKER = "change-me"  # values from .env.example
DEFAULT_DB_POOL_SIZE = 5
DEFAULT_DB_MAX_OVERFLOW = 5
DEFAULT_DB_POOL_TIMEOUT_SECONDS = 10.0
DEFAULT_DB_CONNECT_TIMEOUT_SECONDS = 5.0
DEFAULT_DB_STATEMENT_TIMEOUT_MS = 30_000
DEFAULT_DB_IDLE_IN_TRANSACTION_TIMEOUT_MS = 60_000


LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]


class AppEnv(StrEnum):
    DEV = "dev"
    TEST = "test"
    STAGING = "staging"
    PRODUCTION = "production"


DEPLOYED_ENVS = frozenset({AppEnv.STAGING, AppEnv.PRODUCTION})


class Settings(BaseSettings):
    # hide_input_in_errors: a startup ValidationError must never print raw env values.
    model_config = SettingsConfigDict(frozen=True, extra="ignore", hide_input_in_errors=True)

    # Required (no default) so a deployment that forgets APP_ENV fails instead of booting as dev.
    app_env: AppEnv
    log_level: LogLevel = "INFO"

    # URLs may embed credentials, so they are treated as secrets.
    database_url: SecretStr | None = None
    redis_url: SecretStr | None = None
    secret_key: SecretStr | None = None

    max_request_size: int = Field(default=DEFAULT_MAX_REQUEST_SIZE, gt=0)
    default_retry_limit: int = Field(default=DEFAULT_RETRY_LIMIT, gt=0)
    default_delivery_timeout: float = Field(default=DEFAULT_DELIVERY_TIMEOUT_SECONDS, gt=0)

    # Bounded per-process pool (architecture.md: "Use bounded DB pools").
    db_pool_size: int = Field(default=DEFAULT_DB_POOL_SIZE, gt=0)
    db_max_overflow: int = Field(default=DEFAULT_DB_MAX_OVERFLOW, ge=0)
    db_pool_timeout: float = Field(default=DEFAULT_DB_POOL_TIMEOUT_SECONDS, gt=0)
    db_connect_timeout: float = Field(default=DEFAULT_DB_CONNECT_TIMEOUT_SECONDS, gt=0)
    # Server-side guards so a stuck statement/transaction cannot hold row locks indefinitely.
    db_statement_timeout_ms: int = Field(default=DEFAULT_DB_STATEMENT_TIMEOUT_MS, ge=0)
    db_idle_in_transaction_timeout_ms: int = Field(
        default=DEFAULT_DB_IDLE_IN_TRANSACTION_TIMEOUT_MS, ge=0
    )

    @property
    def is_production(self) -> bool:
        return self.app_env is AppEnv.PRODUCTION

    @field_validator("log_level", mode="before")
    @classmethod
    def _uppercase_log_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value

    @model_validator(mode="after")
    def _require_secrets_when_deployed(self) -> Self:
        if self.app_env not in DEPLOYED_ENVS:
            return self
        required = {
            "DATABASE_URL": self.database_url,
            "REDIS_URL": self.redis_url,
            "SECRET_KEY": self.secret_key,
        }
        missing = [name for name, value in required.items() if _is_blank(value)]
        if missing:
            raise ValueError(f"Missing required settings for {self.app_env}: {', '.join(missing)}")
        placeholders = [
            name
            for name, value in required.items()
            if value is not None and PLACEHOLDER_MARKER in value.get_secret_value().lower()
        ]
        if placeholders:
            raise ValueError(f"Placeholder values are not allowed for: {', '.join(placeholders)}")
        assert self.secret_key is not None  # narrowed by the check above  # noqa: S101
        if len(self.secret_key.get_secret_value()) < MIN_SECRET_KEY_LENGTH:
            raise ValueError(f"SECRET_KEY must be at least {MIN_SECRET_KEY_LENGTH} characters")
        return self


def _is_blank(value: SecretStr | None) -> bool:
    return value is None or not value.get_secret_value().strip()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
