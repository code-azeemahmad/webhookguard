"""Retry classification, backoff and Retry-After (T033, ADR-030)."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.common.config import DEFAULT_RETRY_LIMIT
from app.modules.delivery.forwarding import HTTP_STATUS_ERROR, LOOP_ERROR, response_result
from app.modules.delivery.retries import (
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


def test_default_schedule_outlasts_a_long_outage() -> None:
    def total(jitter: float) -> timedelta:
        waits = (backoff(n, rng=lambda: jitter) for n in range(1, DEFAULT_RETRY_LIMIT))
        return sum(waits, timedelta(0))

    assert DEFAULT_RETRY_LIMIT == 12
    assert total(0.5) == timedelta(hours=10, minutes=15, seconds=30)  # on average
    assert total(1.0) == timedelta(hours=20, minutes=31)


def test_example_and_compose_use_the_default_limit() -> None:
    root = Path(__file__).parents[4]

    assert f"\nDEFAULT_RETRY_LIMIT={DEFAULT_RETRY_LIMIT}\n" in (root / ".env.example").read_text()
    compose = (root / "docker-compose.yml").read_text()
    assert f"${{DEFAULT_RETRY_LIMIT:-{DEFAULT_RETRY_LIMIT}}}" in compose
