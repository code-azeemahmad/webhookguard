"""Bounded raw request capture: headers, query string, and body (T020, ADR-020)."""

from collections.abc import AsyncIterator, Iterable
from http import HTTPStatus

import pytest

from app.common.errors import AppError
from app.modules.ingestion.request_capture import (
    CaptureLimits,
    parse_content_length,
    read_bounded_body,
    select_headers,
    validate_query_string,
)

LIMITS = CaptureLimits(max_body_bytes=10, max_header_count=5, max_header_bytes=200)


def _raw(*pairs: tuple[str, str]) -> list[tuple[bytes, bytes]]:
    return [(n.encode("latin-1"), v.encode("latin-1")) for n, v in pairs]


async def _chunks(parts: Iterable[bytes]) -> AsyncIterator[bytes]:
    for part in parts:
        yield part


def _status(exc: pytest.ExceptionInfo[AppError]) -> tuple[int, str]:
    return exc.value.status_code, exc.value.code


# --- headers -----------------------------------------------------------------------------


def test_keeps_end_to_end_headers_in_order_with_duplicates() -> None:
    raw = _raw(
        ("content-type", "application/json"),
        ("x-signature", "t=1,v1=abc"),
        ("x-signature", "t=1,v1=def"),
        ("user-agent", "Stripe/1.0"),
    )
    assert select_headers(raw, LIMITS) == (
        ("content-type", "application/json"),
        ("x-signature", "t=1,v1=abc"),
        ("x-signature", "t=1,v1=def"),
        ("user-agent", "Stripe/1.0"),
    )


@pytest.mark.parametrize(
    "name",
    [
        # credentials
        "authorization",
        "proxy-authorization",
        "cookie",
        # hop-by-hop and framing
        "connection",
        "keep-alive",
        "proxy-connection",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
        "content-length",
        "expect",
        # added or rewritten by the proxy
        "host",
        "forwarded",
        "x-real-ip",
        "x-forwarded-for",
        "x-forwarded-proto",
        "x-forwarded-host",
        "x-forwarded-anything",
        "x-wg-request-id",
        # the same names to a CGI-style receiver
        "proxy_authorization",
        "transfer_encoding",
        "x_forwarded_for",
    ],
)
def test_drops_credential_hop_by_hop_and_proxy_headers(name: str) -> None:
    assert select_headers(_raw((name, "v"), ("x-kept", "1")), LIMITS) == (("x-kept", "1"),)


def test_provider_request_id_is_kept() -> None:
    assert select_headers(_raw(("X-Request-Id", "req_1")), LIMITS) == (("x-request-id", "req_1"),)


def test_header_names_are_lowercased() -> None:
    assert select_headers(_raw(("X-Event-Id", "1"), ("AUTHORIZATION", "x")), LIMITS) == (
        ("x-event-id", "1"),
    )


def test_drops_headers_named_by_connection() -> None:
    raw = _raw(("connection", "close, X-Hop , keep-alive"), ("x-hop", "1"), ("x-kept", "2"))
    assert select_headers(raw, LIMITS) == (("x-kept", "2"),)


def test_non_ascii_header_bytes_survive_unchanged() -> None:
    raw = [(b"x-name", b"caf\xe9 \xff")]
    ((_, value),) = select_headers(raw, LIMITS)
    assert value.encode("latin-1") == b"caf\xe9 \xff"


def test_header_count_limit_counts_every_received_header() -> None:
    at_limit = _raw(*[("authorization", "x")] * 4, ("x-a", "1"))
    assert select_headers(at_limit, LIMITS) == (("x-a", "1"),)
    with pytest.raises(AppError) as exc:
        select_headers(_raw(*[("x-a", "1")] * 6), LIMITS)
    assert _status(exc) == (HTTPStatus.REQUEST_HEADER_FIELDS_TOO_LARGE, "HEADERS_TOO_LARGE")


def test_header_byte_limit_counts_names_and_values_including_dropped_ones() -> None:
    assert select_headers(_raw(("x-a", "v" * 197)), LIMITS) == (("x-a", "v" * 197),)
    with pytest.raises(AppError) as exc:
        select_headers(_raw(("cookie", "v" * 190), ("x-a", "1234567")), LIMITS)
    assert _status(exc) == (HTTPStatus.REQUEST_HEADER_FIELDS_TOO_LARGE, "HEADERS_TOO_LARGE")


def test_rejects_nul_in_header_value() -> None:
    # JSONB cannot store U+0000; the server's parser normally rejects it first.
    with pytest.raises(AppError) as exc:
        select_headers([(b"x-a", b"a\x00b")], LIMITS)
    assert _status(exc) == (HTTPStatus.BAD_REQUEST, "INVALID_HEADER")


# --- query string ------------------------------------------------------------------------


def test_query_string_is_kept_verbatim() -> None:
    raw = b"b=2&a=1&a=%20x&flag&empty="
    assert validate_query_string(raw) == "b=2&a=1&a=%20x&flag&empty="


def test_empty_query_string() -> None:
    assert validate_query_string(b"") == ""


@pytest.mark.parametrize("raw", [b"a=1 2", b"a=\x00", b"a=\xe9", b"a=\x7f", b"a=1#frag"])
def test_rejects_query_bytes_outside_the_request_target_grammar(raw: bytes) -> None:
    with pytest.raises(AppError) as exc:
        validate_query_string(raw)
    assert _status(exc) == (HTTPStatus.BAD_REQUEST, "INVALID_QUERY_STRING")


def test_rejects_overlong_query_string() -> None:
    validate_query_string(b"a" * 8192)
    with pytest.raises(AppError) as exc:
        validate_query_string(b"a" * 8193)
    assert _status(exc) == (HTTPStatus.REQUEST_URI_TOO_LONG, "QUERY_STRING_TOO_LONG")


# --- body --------------------------------------------------------------------------------


async def test_body_bytes_are_preserved_exactly() -> None:
    body = await read_bounded_body(_chunks([b'{"a":', b"\x00\xff", b"}"]), None, LIMITS)
    assert body == b'{"a":\x00\xff}'


async def test_body_at_the_limit_is_accepted() -> None:
    assert await read_bounded_body(_chunks([b"12345", b"67890", b""]), 10, LIMITS) == (
        b"1234567890"
    )


async def test_declared_length_over_limit_is_rejected_before_reading() -> None:
    async def never_read() -> AsyncIterator[bytes]:
        raise AssertionError("body must not be read")
        yield b""  # pragma: no cover

    with pytest.raises(AppError) as exc:
        await read_bounded_body(never_read(), 11, LIMITS)
    assert _status(exc) == (HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "PAYLOAD_TOO_LARGE")


async def test_streamed_body_over_limit_is_rejected_without_a_declared_length() -> None:
    with pytest.raises(AppError) as exc:
        await read_bounded_body(_chunks([b"123456", b"78901"]), None, LIMITS)
    assert _status(exc) == (HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "PAYLOAD_TOO_LARGE")


async def test_body_longer_than_its_declared_length_is_rejected() -> None:
    with pytest.raises(AppError) as exc:
        await read_bounded_body(_chunks([b"12345"]), 3, LIMITS)
    assert _status(exc) == (HTTPStatus.BAD_REQUEST, "INVALID_BODY_LENGTH")


async def test_body_shorter_than_its_declared_length_is_rejected() -> None:
    with pytest.raises(AppError) as exc:
        await read_bounded_body(_chunks([b"12"]), 3, LIMITS)
    assert _status(exc) == (HTTPStatus.BAD_REQUEST, "INVALID_BODY_LENGTH")


def test_content_length_parsing() -> None:
    assert parse_content_length(None) is None
    assert parse_content_length("0") == 0
    assert parse_content_length("1024") == 1024


@pytest.mark.parametrize("value", ["", "-1", "1.0", " 1", "\u00b2", "\u0661", "1e3"])
def test_malformed_content_length_is_rejected(value: str) -> None:
    with pytest.raises(AppError) as exc:
        parse_content_length(value)
    assert _status(exc) == (HTTPStatus.BAD_REQUEST, "INVALID_BODY_LENGTH")
