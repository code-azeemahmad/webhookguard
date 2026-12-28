"""Application settings loaded from environment variables (see docs/deployment.md)."""

import base64
import re
from enum import StrEnum
from functools import lru_cache
from typing import ClassVar, Literal, Self
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.common.encryption import SecretCipher

DEFAULT_MAX_REQUEST_SIZE = 1_048_576  # 1 MiB starting value; see assumptions #9
# Application-level ingestion header bounds; Nginx allows up to 4 x 16 KiB (ADR-020).
DEFAULT_MAX_REQUEST_HEADER_COUNT = 100
DEFAULT_MAX_REQUEST_HEADER_BYTES = 32_768
DEFAULT_RETRY_LIMIT = 12  # about 10 hours of retries (ADR-030); endpoints may override
DEFAULT_DELIVERY_TIMEOUT_SECONDS = 10.0
MIN_SECRET_KEY_LENGTH = 32
PLACEHOLDER_MARKER = "change-me"  # values from .env.example
DEFAULT_DB_POOL_SIZE = 5
DEFAULT_DB_MAX_OVERFLOW = 5
DEFAULT_DB_POOL_TIMEOUT_SECONDS = 10.0
DEFAULT_DB_CONNECT_TIMEOUT_SECONDS = 5.0
DEFAULT_PUBLIC_BASE_URL = "http://localhost:8080"
# Provisional values (ADR-015); confirm before production.
DEFAULT_SESSION_IDLE_TIMEOUT_SECONDS = 30 * 60
DEFAULT_SESSION_ABSOLUTE_TIMEOUT_SECONDS = 7 * 24 * 60 * 60
SESSION_COOKIE_NAME = "wg_session"
# __Host- prefix: browser enforces Secure, Path=/, and no Domain attribute.
SECURE_SESSION_COOKIE_NAME = "__Host-wg_session"
EGRESS_PROXY_URL_PATTERN = re.compile(r"http://[A-Za-z0-9.-]+:(?P<port>[0-9]{1,5})")
MAX_PORT = 65_535
DEFAULT_HTTP_PORTS = {"http": 80, "https": 443}
DEFAULT_DB_STATEMENT_TIMEOUT_MS = 30_000
DEFAULT_EVENT_RETENTION_DAYS = 30
DEFAULT_DB_IDLE_IN_TRANSACTION_TIMEOUT_MS = 60_000


LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]


def normalize_origin(raw: str) -> str | None:
    """Lowercased ``scheme://host[:port]`` with default ports elided; None if not http(s)."""
    parts = urlsplit(raw.strip())
    if parts.scheme.lower() not in DEFAULT_HTTP_PORTS or not parts.hostname:
        return None
    scheme = parts.scheme.lower()
    try:
        port = parts.port
    except ValueError:
        return None
    host = parts.hostname.lower()
    if port is None or port == DEFAULT_HTTP_PORTS[scheme]:
        return f"{scheme}://{host}"
    return f"{scheme}://{host}:{port}"


class AppEnv(StrEnum):
    DEV = "dev"
    TEST = "test"
    STAGING = "staging"
    PRODUCTION = "production"


DEPLOYED_ENVS = frozenset({AppEnv.STAGING, AppEnv.PRODUCTION})


class Settings(BaseSettings):
    """Settings of the API. Background processes use the subclasses below."""

    # Fields that must be set, without placeholder values, in deployed environments.
    required_when_deployed: ClassVar[tuple[str, ...]] = (
        "database_url",
        "redis_url",
        "secret_key",
        "encryption_keys",
    )

    # hide_input_in_errors: a startup ValidationError must never print raw env values.
    model_config = SettingsConfigDict(frozen=True, extra="ignore", hide_input_in_errors=True)

    # Required (no default) so a deployment that forgets APP_ENV fails instead of booting as dev.
    app_env: AppEnv
    log_level: LogLevel = "INFO"

    # URLs may embed credentials, so they are treated as secrets.
    database_url: SecretStr | None = None
    redis_url: SecretStr | None = None
    secret_key: SecretStr | None = None
    # id:base64-key pairs for stored secrets, the encrypting one first (ADR-034).
    encryption_keys: SecretStr | None = None

    max_request_size: int = Field(default=DEFAULT_MAX_REQUEST_SIZE, gt=0)
    max_request_header_count: int = Field(default=DEFAULT_MAX_REQUEST_HEADER_COUNT, gt=0)
    max_request_header_bytes: int = Field(default=DEFAULT_MAX_REQUEST_HEADER_BYTES, gt=0)
    # Bounded like per-endpoint settings (ADR-018).
    default_retry_limit: int = Field(default=DEFAULT_RETRY_LIMIT, ge=1, le=20)
    default_delivery_timeout: float = Field(default=DEFAULT_DELIVERY_TIMEOUT_SECONDS, ge=1, le=30)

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

    # Public origin of the dashboard/API (scheme://host[:port]). Used for CSRF Origin checks
    # and, later, capture URLs (never derived from the request Host header; ADR-013/015).
    public_base_url: str = DEFAULT_PUBLIC_BASE_URL
    # Origin of the dashboard if it is on another host (ADR-059). Only it may use a session.
    dashboard_origin: str | None = None

    # Port for Prometheus, apart from the API's own; none by default (ADR-042).
    metrics_port: int | None = Field(default=None, gt=0, le=MAX_PORT)

    session_idle_timeout_seconds: int = Field(default=DEFAULT_SESSION_IDLE_TIMEOUT_SECONDS, gt=0)
    session_absolute_timeout_seconds: int = Field(
        default=DEFAULT_SESSION_ABSOLUTE_TIMEOUT_SECONDS, gt=0
    )

    @property
    def is_deployed(self) -> bool:
        return self.app_env in DEPLOYED_ENVS

    @property
    def public_origin(self) -> str:
        origin = normalize_origin(self.public_base_url)
        assert origin is not None  # guaranteed by _validate_public_base_url  # noqa: S101
        return origin

    @property
    def browser_origin(self) -> str:
        """The only origin whose pages may write with a session cookie."""
        return self.dashboard_origin or self.public_origin

    @property
    def session_cookie_secure(self) -> bool:
        return self.is_deployed

    @property
    def session_cookie_name(self) -> str:
        return SECURE_SESSION_COOKIE_NAME if self.session_cookie_secure else SESSION_COOKIE_NAME

    @field_validator("public_base_url")
    @classmethod
    def _validate_public_base_url(cls, value: str) -> str:
        _bare_origin("PUBLIC_BASE_URL", value)
        return value.strip()

    @field_validator("dashboard_origin")
    @classmethod
    def _validate_dashboard_origin(cls, value: str | None) -> str | None:
        return _bare_origin("DASHBOARD_ORIGIN", value) if value else None

    @model_validator(mode="after")
    def _validate_session_lifetimes(self) -> Self:
        if self.session_idle_timeout_seconds > self.session_absolute_timeout_seconds:
            raise ValueError(
                "SESSION_IDLE_TIMEOUT_SECONDS must not exceed SESSION_ABSOLUTE_TIMEOUT_SECONDS"
            )
        return self

    @field_validator("encryption_keys")
    @classmethod
    def _validate_encryption_keys(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None or not value.get_secret_value():  # empty: not configured
            return None
        SecretCipher.from_keys(value)
        return value

    @property
    def secret_cipher(self) -> SecretCipher | None:
        keys = self.encryption_keys
        return None if keys is None else SecretCipher.from_keys(keys)

    @field_validator("log_level", mode="before")
    @classmethod
    def _uppercase_log_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value

    @model_validator(mode="after")
    def _require_secrets_when_deployed(self) -> Self:
        if self.app_env not in DEPLOYED_ENVS:
            return self
        required = {
            name.upper(): _plain(getattr(self, name)) for name in self.required_when_deployed
        }
        missing = [name for name, value in required.items() if not value.strip()]
        if missing:
            raise ValueError(f"Missing required settings for {self.app_env}: {', '.join(missing)}")
        placeholders = [
            name for name, value in required.items() if PLACEHOLDER_MARKER in value.lower()
        ]
        if "ENCRYPTION_KEYS" in required and "ENCRYPTION_KEYS" not in placeholders:
            # The example key is public under any ID, and its base64 form hides the marker.
            encoded = (entry.partition(":")[2] for entry in required["ENCRYPTION_KEYS"].split(","))
            if any(PLACEHOLDER_MARKER.encode() in base64.b64decode(key) for key in encoded):
                placeholders.append("ENCRYPTION_KEYS")
        if placeholders:
            raise ValueError(f"Placeholder values are not allowed for: {', '.join(placeholders)}")
        if "REDIS_URL" in required:
            redis_parts = urlsplit(required["REDIS_URL"])
            if redis_parts.username in (None, "", "default") or not redis_parts.password:
                # The default user is disabled in deployed Redis (ADR-023).
                raise ValueError("REDIS_URL must name a Redis ACL user and password")
        if not self.public_origin.startswith("https://"):
            raise ValueError("PUBLIC_BASE_URL must use https in deployed environments")
        if not self.browser_origin.startswith("https://"):
            raise ValueError("DASHBOARD_ORIGIN must use https in deployed environments")
        if "SECRET_KEY" in required and len(required["SECRET_KEY"]) < MIN_SECRET_KEY_LENGTH:
            raise ValueError(f"SECRET_KEY must be at least {MIN_SECRET_KEY_LENGTH} characters")
        return self


def _bare_origin(name: str, value: str) -> str:
    parts = urlsplit(value.strip())
    bare = parts.path in ("", "/") and not parts.query and not parts.fragment
    no_userinfo = parts.username is None and parts.password is None
    origin = normalize_origin(value)
    if origin is None or not bare or not no_userinfo:
        raise ValueError(f"{name} must be an http(s) origin without credentials, path, or query")
    return origin


def _plain(value: SecretStr | str | None) -> str:
    return value.get_secret_value() if isinstance(value, SecretStr) else value or ""


class DeliverySettings(Settings):
    """Shared by the dispatcher and the worker, which must agree on the limit."""

    # Deliveries in progress per tenant (ADR-029). Below the total number of worker processes,
    # or one tenant's slow destinations can still occupy them all.
    tenant_delivery_limit: int = Field(default=1, ge=1, le=1000)


class DispatcherSettings(DeliverySettings):
    """The outbox dispatcher never uses SECRET_KEY, so it is not given one (ADR-026)."""

    required_when_deployed = ("database_url", "redis_url")


class SweeperSettings(Settings):
    """The sweeper works only in PostgreSQL (ADR-027)."""

    required_when_deployed = ("database_url",)

    # Webhooks, with their attempts, are deleted this long after they were received (ADR-050).
    event_retention_days: int = Field(default=DEFAULT_EVENT_RETENTION_DAYS, ge=1, le=3650)


class MonitorSettings(Settings):
    """The monitor only reads PostgreSQL (ADR-042)."""

    required_when_deployed = ("database_url",)


class WorkerSettings(DeliverySettings):
    """The delivery worker: no SECRET_KEY, but it needs the egress proxy (ADR-026) and the keys
    of the signing secrets (ADR-034)."""

    required_when_deployed = ("database_url", "redis_url", "egress_proxy_url", "encryption_keys")

    # Deliveries in progress per destination host, over all tenants (ADR-033). Above
    # tenant_delivery_limit, or one tenant's backlog can keep a shared host busy for everyone.
    destination_host_limit: int = Field(default=2, ge=1, le=1000)

    # The worker's only route out (ADR-026): http://host:port.
    egress_proxy_url: str | None = None

    @field_validator("egress_proxy_url")
    @classmethod
    def _validate_egress_proxy_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        match = EGRESS_PROXY_URL_PATTERN.fullmatch(value)
        if match is None or not 0 < int(match["port"]) <= MAX_PORT:
            raise ValueError("EGRESS_PROXY_URL must be http://host:port, without credentials")
        return value


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
