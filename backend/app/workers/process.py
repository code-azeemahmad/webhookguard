"""Shared by the background processes: worker, outbox dispatcher and sweeper."""

import logging
import signal
import threading
from typing import Any

from sqlalchemy.exc import ProgrammingError, SQLAlchemyError

MAX_DB_ERROR_WAIT_SECONDS = 30.0
_MAX_WAIT_EXPONENT = 16  # bounds 2.0 ** n: it overflows after ~1,000 consecutive errors


def db_error_wait(errors: int) -> float:
    """Seconds to wait after ``errors`` consecutive database errors: 1 s doubling to 30 s."""
    return min(MAX_DB_ERROR_WAIT_SECONDS, 2.0 ** min(errors - 1, _MAX_WAIT_EXPONENT))


def describe_db_error(exc: SQLAlchemyError) -> dict[str, str | int]:
    """Type and SQLSTATE only: messages can carry connection details or row values."""
    sqlstate = getattr(getattr(exc, "orig", None), "sqlstate", None)
    return {"error_type": type(exc).__name__, "sqlstate": sqlstate or "none"}


def db_error_level(exc: SQLAlchemyError) -> int:
    """A missing grant or column (ProgrammingError) does not heal by itself, unlike an outage."""
    return logging.ERROR if isinstance(exc, ProgrammingError) else logging.WARNING


def stop_on_signals() -> threading.Event:
    """An event set by SIGTERM or SIGINT, for a graceful stop."""
    stop = threading.Event()

    def request_stop(*_: Any) -> None:
        # Event.set() takes a lock that the interrupted main thread may hold inside
        # stop.wait(); setting it from another thread cannot deadlock the handler.
        threading.Thread(target=stop.set, daemon=True).start()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    return stop
