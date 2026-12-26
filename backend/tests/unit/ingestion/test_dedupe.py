"""Dedupe key extraction (T022, ADR-022)."""

import hashlib
import json
from datetime import UTC, datetime

import pytest

from app.modules.endpoints.models import DedupeStrategy
from app.modules.events.models import DEDUPE_KEY_MAX_LENGTH, DedupeOutcome
from app.modules.ingestion.dedupe import (
    MAX_RAW_VALUE_LENGTH,
    DedupeKey,
    dedupe_key,
)
from app.modules.ingestion.request_capture import CapturedRequest, Headers

DISABLED = DedupeKey(DedupeOutcome.DISABLED, None)
MISSING = DedupeKey(DedupeOutcome.MISSING, None)


def _request(body: bytes = b"{}", *headers: tuple[str, str]) -> CapturedRequest:
    pairs: Headers = tuple(headers)
    return CapturedRequest(
        method="POST",
        query_string="",
        headers=pairs,
        content_type=None,
        body=body,
        received_at=datetime(2026, 12, 9, tzinfo=UTC),
    )


def _keyed(key: str) -> DedupeKey:
    return DedupeKey(DedupeOutcome.KEYED, key)


def test_disabled_strategy_never_extracts_a_key() -> None:
    request = _request(b'{"id":"evt_1"}', ("x-github-delivery", "d-1"))
    assert dedupe_key(DedupeStrategy.NONE, None, request) == DISABLED


# --- Stripe: top-level JSON "id" -----------------------------------------------------------


def test_stripe_uses_the_event_id_from_the_body() -> None:
    body = b'{"id": "evt_1NG8Du2eZvKYlo2C", "object": "event", "data": {"id": "pi_1"}}'
    assert dedupe_key(DedupeStrategy.STRIPE, None, _request(body)) == _keyed(
        "stripe:evt_1NG8Du2eZvKYlo2C"
    )


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"not json",
        b"[]",
        b'"evt_1"',
        b'{"object": "event"}',
        b'{"id": ""}',
        b'{"id": 42}',
        b'{"id": null}',
        b'{"data": {"id": "evt_nested"}}',
        b'{"id": "evt_a", "id": "evt_b"}',  # ambiguous: which one did the provider mean?
        b'{"id": "evt_1", "data": {"k": 1, "k": 2}}',  # duplicate keys anywhere
        b"\xff\xfe\x00",
        b"[" * 100_000 + b"]" * 100_000,  # nesting deep enough to hit the recursion limit
    ],
)
def test_stripe_without_a_usable_id_is_missing(body: bytes) -> None:
    assert dedupe_key(DedupeStrategy.STRIPE, None, _request(body)) == MISSING


# --- header-based: presets and custom ---------------------------------------------------


@pytest.mark.parametrize(
    ("strategy", "header", "expected"),
    [
        (DedupeStrategy.GITHUB, "x-github-delivery", "github:72d3162e-cc78-11e3-81ab"),
        (DedupeStrategy.SHOPIFY, "x-shopify-webhook-id", "shopify:72d3162e-cc78-11e3-81ab"),
    ],
)
def test_presets_read_the_provider_delivery_header(
    strategy: DedupeStrategy, header: str, expected: str
) -> None:
    request = _request(
        b"{}", ("content-type", "application/json"), (header, "72d3162e-cc78-11e3-81ab")
    )
    assert dedupe_key(strategy, None, request) == _keyed(expected)


def test_custom_header_is_namespaced_by_its_name() -> None:
    request = _request(b"{}", ("idempotency-key", "abc-123"))
    assert dedupe_key(DedupeStrategy.HEADER, "idempotency-key", request) == _keyed(
        "header:idempotency-key:abc-123"
    )


def test_header_lookup_is_case_insensitive() -> None:
    request = _request(b"{}", ("X-GitHub-Delivery", "d-1"))
    assert dedupe_key(DedupeStrategy.GITHUB, None, request) == _keyed("github:d-1")


@pytest.mark.parametrize(
    "headers",
    [
        (),
        (("x-github-delivery", ""),),
        (("x-github-delivery", "d-1"), ("x-github-delivery", "d-2")),  # ambiguous
        (("x-github-delivery", "d-1"), ("x-github-delivery", "d-1")),
    ],
)
def test_absent_empty_or_repeated_header_is_missing(headers: tuple[tuple[str, str], ...]) -> None:
    assert dedupe_key(DedupeStrategy.GITHUB, None, _request(b"{}", *headers)) == MISSING


def test_values_are_exact_not_normalised() -> None:
    upper = dedupe_key(DedupeStrategy.GITHUB, None, _request(b"{}", ("x-github-delivery", "ABC")))
    lower = dedupe_key(DedupeStrategy.GITHUB, None, _request(b"{}", ("x-github-delivery", "abc")))
    assert upper != lower


def test_identical_payloads_without_keys_are_never_duplicates() -> None:
    """FR-08: dedupe never falls back to hashing the body."""
    for strategy in (DedupeStrategy.GITHUB, DedupeStrategy.STRIPE):
        assert dedupe_key(strategy, None, _request(b'{"same": 1}')) == MISSING


# --- bounding stored keys --------------------------------------------------------------


def _digest(namespace: str, value: str) -> str:
    return f"{namespace}:sha256:{hashlib.sha256(value.encode('utf-8')).hexdigest()}"


def test_long_values_are_stored_as_a_digest() -> None:
    at_limit = "a" * MAX_RAW_VALUE_LENGTH
    request = _request(b"{}", ("x-github-delivery", at_limit))
    assert dedupe_key(DedupeStrategy.GITHUB, None, request) == _keyed(f"github:{at_limit}")

    over = "a" * (MAX_RAW_VALUE_LENGTH + 1)
    request = _request(b"{}", ("x-github-delivery", over))
    assert dedupe_key(DedupeStrategy.GITHUB, None, request) == _keyed(_digest("github", over))


@pytest.mark.parametrize("value", ["café", "a\u0000b", "tab\there", "evt_\u2028"])
def test_non_printable_or_non_ascii_values_are_stored_as_a_digest(value: str) -> None:
    body = json.dumps({"id": value}).encode()
    assert dedupe_key(DedupeStrategy.STRIPE, None, _request(body)) == _keyed(
        _digest("stripe", value)
    )


def test_a_raw_value_cannot_collide_with_a_digest() -> None:
    """A sender cannot send a literal "sha256:<hex>" that matches another event's digest."""
    long_value = "x" * (MAX_RAW_VALUE_LENGTH + 1)
    digest_key = dedupe_key(
        DedupeStrategy.GITHUB, None, _request(b"{}", ("x-github-delivery", long_value))
    ).key
    assert digest_key is not None
    forged_value = digest_key.removeprefix("github:")
    forged = dedupe_key(
        DedupeStrategy.GITHUB, None, _request(b"{}", ("x-github-delivery", forged_value))
    )
    assert forged.key != digest_key


def test_header_strategy_without_a_name_is_a_programming_error() -> None:
    # The database forbids this combination (ck_webhook_endpoints_dedupe_header_iff_...).
    with pytest.raises(ValueError, match="header name"):
        dedupe_key(DedupeStrategy.HEADER, None, _request())


@pytest.mark.parametrize(
    "body",
    [
        '{"id":"evt_1"}'.encode("utf-16"),
        b'{"id":"evt_\xff"}',
        b'\xef\xbb\xbf{"id":"evt_1"}',
    ],
)
def test_stripe_body_must_be_strict_utf8(body: bytes) -> None:
    assert dedupe_key(DedupeStrategy.STRIPE, None, _request(body)) == MISSING


def test_verified_requests_have_their_own_keys() -> None:
    request = _request(b"{}", ("x-github-delivery", "d-1"))

    unchecked = dedupe_key(DedupeStrategy.GITHUB, None, request)
    verified = dedupe_key(DedupeStrategy.GITHUB, None, request, verified=True)
    longest = dedupe_key(
        DedupeStrategy.HEADER, "h" * 64, _request(b"", ("h" * 64, "v" * 200)), verified=True
    )

    assert (unchecked.key, verified.key) == ("github:d-1", "verified:github:d-1")
    assert longest.key is not None and len(longest.key) <= DEDUPE_KEY_MAX_LENGTH
