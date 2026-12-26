"""The application's log as the deployed process prints it."""

import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from app.common.logging import JsonFormatter


class LogLines(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.setFormatter(JsonFormatter())
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self.format(record))

    def named(self, message: str) -> list[dict[str, Any]]:
        return [line for line in map(json.loads, self.lines) if line["message"] == message]


@contextmanager
def captured_log_lines() -> Iterator[LogLines]:
    handler = LogLines()
    logger = logging.getLogger("app")
    level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        yield handler
    finally:
        logger.removeHandler(handler)
        logger.setLevel(level)
