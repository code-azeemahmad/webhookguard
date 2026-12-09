"""Celery's log records never carry message content (ADR-023)."""

import io
import json
import logging

import pytest

from app.common.logging import JsonFormatter
from app.workers.logs import WITHHELD, CeleryLogSanitizer, install_celery_log_sanitizer

SECRET = "payload-secret-zz9"
# Celery's success template (celery/app/trace.py LOG_SUCCESS).
SUCCESS = "Task %(name)s[%(id)s] succeeded in %(runtime)ss: %(return_value)s"


def _emit(logger_name: str, level: int, msg: str, args: object, **extra: object) -> str:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    handler.addFilter(CeleryLogSanitizer())
    record = logging.LogRecord(logger_name, level, __file__, 1, msg, None, None)
    record.args = args  # type: ignore[assignment]
    for key, value in extra.items():
        setattr(record, key, value)
    handler.handle(record)
    return stream.getvalue()


def test_task_context_keeps_safe_fields_and_withholds_content() -> None:
    context = {
        "id": "t-1",
        "name": "webhookguard.deliver_event",
        "runtime": 0.1,
        "return_value": SECRET,
        "args": f"['{SECRET}']",
        "kwargs": SECRET,
    }

    line = _emit("celery.app.trace", logging.INFO, SUCCESS, context, data=context)

    assert SECRET not in line
    message = json.loads(line)["message"]
    assert message == f"Task webhookguard.deliver_event[t-1] succeeded in 0.1s: {WITHHELD}"
    assert "data" not in json.loads(line)


def test_error_templates_withhold_interpolated_bodies() -> None:
    line = _emit(
        "celery.worker.consumer.consumer",
        logging.CRITICAL,
        "Can't decode message body: %r (type:%r encoding:%r raw:%r')",
        (SECRET, "pickle", "binary", SECRET),
    )

    assert SECRET not in line
    assert WITHHELD in line


def test_info_tuple_args_are_kept() -> None:
    line = _emit("celery.worker.consumer.connection", logging.INFO, "Connected to %s", ("r",))
    assert json.loads(line)["message"] == "Connected to r"


@pytest.mark.parametrize("name", ["app.workers.tasks", "uvicorn.error", "celeryish"])
def test_other_loggers_are_untouched(name: str) -> None:
    line = _emit(name, logging.ERROR, "value %s", (SECRET,), data={"x": SECRET})
    assert SECRET in line


def test_install_is_idempotent() -> None:
    logger = logging.getLogger("wg.test.sanitizer")
    handler = logging.StreamHandler(io.StringIO())
    logger.addHandler(handler)
    try:
        install_celery_log_sanitizer(logger)
        install_celery_log_sanitizer(logger)
        assert sum(isinstance(f, CeleryLogSanitizer) for f in handler.filters) == 1
    finally:
        logger.removeHandler(handler)
