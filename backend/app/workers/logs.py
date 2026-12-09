"""Sanitise Celery's own log records (ADR-023).

Celery logs task arguments (``argsrepr``, which a broker writer controls), return values,
exception text and, on decode errors, whole message bodies, both as ``%``-format arguments
and as an ``extra={"data": ...}`` dict that the JSON formatter would emit verbatim. This
handler filter keeps only fields Celery itself generates and withholds everything else.
"""

import logging
from collections.abc import Mapping

WITHHELD = "[withheld]"
CELERY_LOGGER_PREFIXES = ("celery", "kombu")
# Fields of Celery's task log templates (app/trace.py, worker/strategy.py) that come from
# the worker itself or the task registry, not from message content.
SAFE_CONTEXT_KEYS = frozenset({"id", "name", "runtime", "hostname", "description", "internal"})


def _is_celery_record(record: logging.LogRecord) -> bool:
    return record.name.split(".", 1)[0] in CELERY_LOGGER_PREFIXES


class CeleryLogSanitizer(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if not _is_celery_record(record):
            return True
        if hasattr(record, "data"):
            del record.data
        args = record.args
        if isinstance(args, Mapping):
            record.args = {k: v if k in SAFE_CONTEXT_KEYS else WITHHELD for k, v in args.items()}
        elif args and record.levelno >= logging.WARNING:
            # Error templates (decode, unknown or invalid task) interpolate message bodies.
            record.args = tuple(WITHHELD for _ in args)
        return True


def install_celery_log_sanitizer(logger: logging.Logger | None = None) -> None:
    """Attach the filter to every handler on ``logger`` (root by default). Idempotent."""
    for handler in (logger or logging.getLogger()).handlers:
        if not any(isinstance(f, CeleryLogSanitizer) for f in handler.filters):
            handler.addFilter(CeleryLogSanitizer())
