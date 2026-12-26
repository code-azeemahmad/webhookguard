"""Structured JSON logging with sensitive-key redaction (stdlib only)."""

import json
import logging
import re
import sys
import traceback
from collections.abc import Mapping, Set
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel

REDACTED = "[REDACTED]"

# Names are normalized (words_of) and matched by substring, so
# "signing_secret", "X-Hub-Signature-256" and "refreshToken" are all covered.
SENSITIVE_KEY_MARKERS = (
    "authorization",
    "cookie",
    "api-key",
    "password",
    "secret",
    "token",
    "signature",
    "hmac",  # X-Shopify-Hmac-Sha256
    "x-auth",
    "access-key",
    "accesskey",
    "private-key",
    "privatekey",
    "signing-key",
    "encryption-key",
    "apikey",
    "credential",
    "jwt",
    "passwd",
    "passphrase",
    "database-url",
    "databaseurl",
    "redis-url",
)

# Uvicorn's access log records full paths, which will include capture tokens
# (/webhooks/in/{token}). It stays disabled; a redacting access log arrives in T061.
UVICORN_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access")
UVICORN_ACCESS_LOGGER = "uvicorn.access"
# They log full destination URLs at INFO and request headers at DEBUG.
HTTP_CLIENT_LOGGERS = ("httpx", "httpcore")

# Populated by request middleware (T061); read here so every log line carries it.
correlation_id_var: ContextVar[str | None] = ContextVar("correlation_id", default=None)

_STANDARD_RECORD_ATTRS = frozenset(
    vars(logging.LogRecord("", 0, "", 0, "", None, None)).keys()
    | {"message", "asctime", "color_message"}  # color_message: uvicorn ANSI duplicate
)


_CAMEL_CASE_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_SEPARATORS = re.compile(r"[\W_]+")


def words_of(name: str) -> str:
    """The words of a name, lowercase and joined by "-": ``apiKey`` and ``API_KEY`` give
    ``api-key``."""
    return _SEPARATORS.sub("-", _CAMEL_CASE_BOUNDARY.sub("-", name)).lower()


def is_sensitive_key(key: object) -> bool:
    """Whether a field or header with this name may hold a credential or signature."""
    text = key.decode("latin-1") if isinstance(key, bytes) else str(key)
    # Also without splitting words: "passWord" and "APIkey" would otherwise fall apart.
    forms = (words_of(text), _SEPARATORS.sub("-", text).lower())
    return any(marker in form for form in forms for marker in SENSITIVE_KEY_MARKERS)


def _decode(value: object) -> object:
    return value.decode("latin-1") if isinstance(value, bytes) else value


def _is_header_pairs(items: list[Any] | tuple[Any, ...]) -> bool:
    return bool(items) and all(
        isinstance(item, list | tuple) and len(item) == 2 and isinstance(item[0], str | bytes)
        for item in items
    )


def redact(value: Any) -> Any:
    """Return a copy of ``value`` with sensitive keys masked, recursively. Never mutates."""
    if isinstance(value, BaseModel):
        return redact(value.model_dump())
    if isinstance(value, Mapping):
        return {k: REDACTED if is_sensitive_key(k) else redact(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        if _is_header_pairs(value):
            return [
                [_decode(k), REDACTED if is_sensitive_key(k) else redact(_decode(v))]
                for k, v in value
            ]
        return [redact(item) for item in value]
    if isinstance(value, Set):
        return [redact(item) for item in value]
    return value


MAX_EXCEPTION_CHAIN = 10


def _sqlstate(exc: BaseException) -> str | None:
    """PostgreSQL SQLSTATE from a SQLAlchemy DBAPIError (psycopg or asyncpg), if any."""
    original = getattr(exc, "orig", None)
    for candidate in (original, getattr(original, "__cause__", None)):
        code = getattr(candidate, "sqlstate", None)
        if isinstance(code, str):
            return code
    return None


def format_exception_without_messages(exc: BaseException) -> str:
    """Traceback frames and exception types for the whole chain, with messages withheld.

    Exception text can carry payload data or secrets (e.g. PostgreSQL echoes rejected values).
    """
    parts: list[str] = []
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen and len(parts) < MAX_EXCEPTION_CHAIN:
        seen.add(id(current))
        frames = "".join(traceback.format_tb(current.__traceback__))
        parts.append(f"{type(current).__qualname__}: <message withheld>\n{frames}")
        current = current.__cause__ or current.__context__
    return "\n-- caused by --\n".join(parts)


class JsonFormatter(logging.Formatter):
    def __init__(self, *, include_exception_messages: bool = False) -> None:
        super().__init__()
        self.include_exception_messages = include_exception_messages

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        correlation_id = correlation_id_var.get()
        if correlation_id is not None:
            payload["correlation_id"] = correlation_id
        extras = redact({k: v for k, v in vars(record).items() if k not in _STANDARD_RECORD_ATTRS})
        # Extras may not overwrite core fields (prevents log spoofing).
        payload.update({k: v for k, v in extras.items() if k not in payload})
        if record.exc_info and record.exc_info[1] is not None:
            exc = record.exc_info[1]
            payload["exc_type"] = type(exc).__name__
            sqlstate = _sqlstate(exc)
            if sqlstate is not None:
                payload["sqlstate"] = sqlstate
            payload["exc_info"] = (
                self.formatException(record.exc_info)
                if self.include_exception_messages
                else format_exception_without_messages(exc)
            )
        return json.dumps(payload, default=str)


def configure_logging(level: str = "INFO", *, include_exception_messages: bool = False) -> None:
    """Install the JSON handler on the root logger. Idempotent; keeps foreign handlers.

    Call from the process entry point, not from the app factory. Exception messages are
    withheld unless explicitly enabled (local development and tests only).
    """
    root = logging.getLogger()
    for existing in [h for h in root.handlers if isinstance(h.formatter, JsonFormatter)]:
        root.removeHandler(existing)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter(include_exception_messages=include_exception_messages))
    root.addHandler(handler)
    root.setLevel(level.upper())

    for name in UVICORN_LOGGERS:
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers = []
        uvicorn_logger.propagate = True
    logging.getLogger(UVICORN_ACCESS_LOGGER).disabled = True
    for name in HTTP_CLIENT_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
