"""Retry classification, backoff and Retry-After (T033, ADR-030)."""

from datetime import UTC, datetime, timedelta

import pytest

from app.modules.delivery.forwarding import HTTP_STATUS_ERROR, LOOP_ERROR, response_result
from app.modules.delivery.retries import (
    FIRST_RETRY_DELAY,
    MAX_RETRY_DELAY,
    MIN_RETRY_DELAY,
    backoff,
    retry_after,
    retry_delay,
)
from app.modules.delivery.transport import FailureKind, OutboundResponse

NOW = datetime(2026, 12, 26, 12, 0, 0, tzinfo=UTC)
MINUTE = timedelta(minutes=1)


@pytest.mark.parametrize("status", [302, 400, 401, 404, 408, 422, 429, 500, 503])
def test_other_statuses_are_retried(status: int) -> None:
    assert retry_delay(HTTP_STATUS_ERROR, status, None, 1) is not None


def test_gone_is_not_retried_even_if_the_destination_asks() -> None:
    assert retry_delay(HTTP_STATUS_ERROR, 410, MINUTE, 1) is None


@pytest.mark.parametrize("kind", [*FailureKind, LOOP_ERROR])
def test_only_blocked_destinations_fail_for_good_without_an_answer(kind: str) -> None:
    assert (retry_delay(kind, None, None, 1) is None) == (kind == "blocked")


@pytest.mark.parametrize(
    ("attempt", "longest"), [(1, 1), (2, 2), (3, 4), (7, 64), (9, 256), (10, 360), (5000, 360)]
)
def test_longest_wait_doubles_up_to_the_maximum(attempt: int, longest: int) -> None:
    assert backoff(attempt, rng=lambda: 1.0) == longest * MINUTE


def test_jitter_covers_the_whole_range() -> None:
    assert backoff(4, rng=lambda: 0.0) == MIN_RETRY_DELAY
    assert backoff(4, rng=lambda: 0.25) == 2 * MINUTE
    delays = {backoff(4) for _ in range(20)}
    assert len(delays) > 1 and max(delays) <= 8 * MINUTE


def test_backoff_rejects_attempt_zero() -> None:
    with pytest.raises(ValueError, match="attempt_number"):
        backoff(0)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("120", 2 * MINUTE),
        (" 0 ", timedelta(0)),
        ("999999", MAX_RETRY_DELAY),
        ("9" * 5000, MAX_RETRY_DELAY),  # int() refuses this many digits
        ("Sat, 26 Dec 2026 12:10:00 GMT", 10 * MINUTE),
        ("Sat, 26 Dec 2026 12:10:00 -0000", 10 * MINUTE),
        ("Sat, 26 Dec 2026 14:10:00 +0200", 10 * MINUTE),
        ("Sat, 26 Dec 2026 11:00:00 GMT", timedelta(0)),  # already past
        ("Fri, 31 Dec 9999 23:59:59 GMT", MAX_RETRY_DELAY),
        ("Fri, 31 Dec 9999 23:59:59 -2359", MAX_RETRY_DELAY),
    ],
)
def test_retry_after_is_read_and_bounded(value: str, expected: timedelta) -> None:
    assert retry_after([("Retry-After", value)], NOW) == expected


@pytest.mark.parametrize(
    "value", ["", "-5", "+5", "1.5", "1e3", "soon", "\u0665", "Sat, 99 Dec 2026 12:00:00 GMT"]
)
def test_invalid_retry_after_is_ignored(value: str) -> None:
    assert retry_after([("Retry-After", value)], NOW) is None


def test_retry_after_is_found_in_any_case_and_the_first_counts() -> None:
    headers = [("date", "x"), ("RETRY-AFTER", "60"), ("retry-after", "120")]

    assert retry_after(headers, NOW) == MINUTE
    assert retry_after([("date", "x")], NOW) is None


def test_destination_can_lengthen_the_wait_but_not_shorten_it() -> None:
    def delay(asked: timedelta) -> timedelta | None:
        return retry_delay(HTTP_STATUS_ERROR, 503, asked, 4, rng=lambda: 0.5)

    assert delay(timedelta(0)) == 4 * MINUTE
    assert delay(30 * MINUTE) == 30 * MINUTE


def test_response_carries_what_the_destination_asked_for() -> None:
    headers = (("Retry-After", "60"),)

    failed = response_result(OutboundResponse(429, b"", False, headers), 1)
    delivered = response_result(OutboundResponse(200, b"", False, headers), 1)

    assert (failed.retry_after, delivered.retry_after) == (MINUTE, None)


def test_default_schedule_outlasts_a_short_outage() -> None:
    # 8 attempts by default: 7 waits, about an hour on average and two at most.
    longest = sum((backoff(n, rng=lambda: 1.0) for n in range(1, 8)), timedelta(0))

    assert FIRST_RETRY_DELAY == MINUTE
    assert longest == 127 * MINUTE
