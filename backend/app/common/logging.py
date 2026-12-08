"""Structured JSON logging with sensitive-key redaction (stdlib only)."""

import json
import logging
import sys
from collections.abc import Mapping, Set
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel

REDACTED = "[REDACTED]"

# Keys are normalized (lowercase, "_" -> "-") and matched by substring, so
# "signing_secret", "X-Hub-Signature-256" and "refresh_token" are all covered.
SENSITIVE_KEY_MARKERS = (
    "authorization",
    "cookie",
    "api-key",
    "password",
    "secret",
    "token",
    "signature",
    "database-url",
    "redis-url",
)

# Uvicorn's access log records full paths, which will include capture tokens
# (/webhooks/in/{token}). It stays disabled; a redacting access log arrives in T061.
UVICORN_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access")
UVICORN_ACCESS_LOGGER = "uvicorn.access"

# Populated by request middleware (T061); read here so every log line carries it.
correlation_id_var: ContextVar[str | None] = ContextVar("correlation_id", default=None)

_STANDARD_RECORD_ATTRS = frozenset(
    vars(logging.LogRecord("", 0, "", 0, "", None, None)).keys()
    | {"message", "asctime", "color_message"}  # color_message: uvicorn ANSI duplicate
)


def _normalize_key(key: object) -> str:
    text = key.decode("latin-1") if isinstance(key, bytes) else str(key)
    return text.lower().replace("_", "-")


def _is_sensitive(key: object) -> bool:
    normalized = _normalize_key(key)
    return any(marker in normalized for marker in SENSITIVE_KEY_MARKERS)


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
        return {k: REDACTED if _is_sensitive(k) else redact(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        if _is_header_pairs(value):
            return [
                [_decode(k), REDACTED if _is_sensitive(k) else redact(_decode(v))] for k, v in value
            ]
        return [redact(item) for item in value]
    if isinstance(value, Set):
        return [redact(item) for item in value]
    return value


class JsonFormatter(logging.Formatter):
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
        if record.exc_info and record.exc_info[0] is not None:
            payload["exc_type"] = record.exc_info[0].__name__
            payload["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def configure_logging(level: str = "INFO") -> None:
    """Install the JSON handler on the root logger. Idempotent; keeps foreign handlers.

    Call from the process entry point, not from the app factory.
    """
    root = logging.getLogger()
    for existing in [h for h in root.handlers if isinstance(h.formatter, JsonFormatter)]:
        root.removeHandler(existing)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root.addHandler(handler)
    root.setLevel(level.upper())

    for name in UVICORN_LOGGERS:
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers = []
        uvicorn_logger.propagate = True
    logging.getLogger(UVICORN_ACCESS_LOGGER).disabled = True
