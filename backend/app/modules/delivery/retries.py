"""When a failed delivery is tried again, if at all (T033, ADR-030). Pure functions."""

import random
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime

from app.modules.delivery.transport import FailureKind

# Longest wait before attempt 2; doubles with each attempt, up to the maximum.
FIRST_RETRY_DELAY = timedelta(minutes=1)
# Long enough for the dispatcher to mark the last message sent. If it did so after the event was
# due again, the used-up message would look like a new one and hold the retry up for minutes.
MIN_RETRY_DELAY = timedelta(seconds=5)
MAX_RETRY_DELAY = timedelta(hours=6)
# While another delivery to the same host is in progress (ADR-033). Random, so that waiting
# events do not all come back together.
HOST_BUSY_DELAY_RANGE = (MIN_RETRY_DELAY, timedelta(seconds=15))
_MAX_DOUBLINGS = 20  # keeps the delay from overflowing

HTTP_GONE = 410
RETRY_AFTER_HEADER = "retry-after"
_MAX_SECONDS_DIGITS = 9  # longer numbers are far above the maximum, and slow to parse


def is_permanent(error_type: str, http_status_code: int | None) -> bool:
    """Whether trying again is pointless. Everything else may be a passing fault or a mistake
    that the receiver can still correct, a 404 included (product owner, 2026-12-26)."""
    return error_type == FailureKind.BLOCKED or http_status_code == HTTP_GONE


def backoff(attempt_number: int, rng: Callable[[], float] = random.random) -> timedelta:
    """Full jitter: anywhere from the minimum to the longest wait after this attempt, so that
    events which failed together are not all sent again together."""
    if attempt_number < 1:
        raise ValueError("attempt_number must be at least 1")
    longest: timedelta = FIRST_RETRY_DELAY * 2 ** min(attempt_number - 1, _MAX_DOUBLINGS)
    delay: timedelta = min(longest, MAX_RETRY_DELAY) * rng()
    return max(delay, MIN_RETRY_DELAY)


def host_busy_delay(rng: Callable[[], float] = random.random) -> timedelta:
    shortest, longest = HOST_BUSY_DELAY_RANGE
    return shortest + (longest - shortest) * rng()


def retry_after(headers: Iterable[tuple[str, str]], now: datetime) -> timedelta | None:
    """How long the destination asks us to wait: seconds or a date (RFC 9110), at most
    ``MAX_RETRY_DELAY``. None without a valid header; of several, the first counts."""
    value = next((v.strip() for name, v in headers if name.lower() == RETRY_AFTER_HEADER), "")
    if value.isascii() and value.isdigit():
        if len(value) > _MAX_SECONDS_DIGITS:
            return MAX_RETRY_DELAY
        return min(timedelta(seconds=int(value)), MAX_RETRY_DELAY)
    try:
        at = parsedate_to_datetime(value)
        # "-0000" gives a time without a zone, which HTTP takes as UTC.
        wait = (at if at.tzinfo else at.replace(tzinfo=UTC)) - now
    except (ValueError, OverflowError):
        return None
    return max(timedelta(0), min(wait, MAX_RETRY_DELAY))


def retry_delay(
    error_type: str,
    http_status_code: int | None,
    asked: timedelta | None,
    attempt_number: int,
    rng: Callable[[], float] = random.random,
) -> timedelta | None:
    """How long to wait after failed attempt ``attempt_number``; None to give up at once.

    Never sooner than the destination ``asked``, but its wish does not shorten the backoff.
    """
    if is_permanent(error_type, http_status_code):
        return None
    return max(backoff(attempt_number, rng), asked or timedelta(0))
