"""What is sent to the destination and what is kept of its answer (T032, ADR-028)."""

import uuid

import pytest

from app.modules.delivery.forwarding import (
    MAX_RESPONSE_HEADER_CHARS,
    MAX_RESPONSE_HEADERS,
    failure_result,
    forwarded_headers,
    is_own_delivery,
    response_result,
)
from app.modules.delivery.models import (
    ERROR_TYPE_MAX_LENGTH,
    RESPONSE_EXCERPT_BYTES,
)
from app.modules.delivery.transport import FailureKind, OutboundResponse

EVENT_ID = uuid.UUID("0b5f4a5e-8f43-4c1b-9f0e-2d7a1c3b4e5f")


def _response(
    status: int = 200, body: bytes = b"", headers: tuple[tuple[str, str], ...] = ()
) -> OutboundResponse:
    return OutboundResponse(status, body, truncated=False, headers=headers)


def test_forwards_every_stored_header_and_identifies_the_event() -> None:
    stored = [["stripe-signature", "t=1,v1=x"], ["x-tag", "a"], ["x-tag", "b"]]

    assert forwarded_headers(stored, EVENT_ID, 2, 3) == (
        ("stripe-signature", "t=1,v1=x"),
        ("x-tag", "a"),
        ("x-tag", "b"),
        ("X-WebhookGuard-Event-Id", str(EVENT_ID)),
        ("X-WebhookGuard-Generation", "2"),
        ("X-WebhookGuard-Attempt", "3"),
    )


def test_provider_cannot_set_our_headers() -> None:
    stored = [["x-webhookguard-event-id", "forged"], ["X_WebhookGuard_Other", "forged"]]

    assert "forged" not in dict(forwarded_headers(stored, EVENT_ID, 1, 1)).values()


@pytest.mark.parametrize("name", ["x-webhookguard-event-id", "X_WebhookGuard_Event_Id"])
def test_recognises_our_own_deliveries(name: str) -> None:
    assert is_own_delivery([["a", "b"], [name, "x"]])
    assert is_own_delivery(forwarded_headers([], EVENT_ID, 1, 1))
    assert not is_own_delivery([["x-event-id", "x"]])


@pytest.mark.parametrize(
    ("status", "last_error"),
    [
        (200, None),
        (204, None),
        (299, None),
        (301, "http_301"),
        (404, "http_404"),
        (503, "http_503"),
    ],
)
def test_only_2xx_is_a_success(status: int, last_error: str | None) -> None:
    result = response_result(_response(status), 12)

    assert (result.http_status_code, result.duration_ms) == (status, 12)
    assert result.last_error == last_error
    assert (result.error_type is None) == (last_error is None)


@pytest.mark.parametrize("kind", list(FailureKind))
def test_failure_without_an_answer_keeps_its_kind(kind: FailureKind) -> None:
    result = failure_result(kind, 5)

    assert result.error_type == result.last_error == kind.value
    assert result.http_status_code is None and result.response_headers is None
    assert len(kind.value) <= ERROR_TYPE_MAX_LENGTH


def test_excerpt_is_bounded_and_always_storable_text() -> None:
    whole = response_result(_response(body=b"a" * (RESPONSE_EXCERPT_BYTES + 1)), 1)
    binary = response_result(_response(body=b"\x00\xff ok"), 1)

    assert whole.response_body_excerpt == "a" * RESPONSE_EXCERPT_BYTES
    assert binary.response_body_excerpt == "\ufffd\ufffd ok"


def test_response_headers_never_include_cookies_or_credentials() -> None:
    headers = (
        ("Set-Cookie", "session=s"),
        ("set-cookie2", "s"),
        ("Authorization", "s"),
        ("Set_Cookie", "s"),
        ("Retry-After", "5"),
        ("X-Nul", "a\x00b"),
    )

    kept = response_result(_response(headers=headers), 1).response_headers

    assert kept == (("retry-after", "5"), ("x-nul", "a\ufffdb"))


def test_response_headers_are_bounded() -> None:
    many = tuple((f"h{i}", "v") for i in range(MAX_RESPONSE_HEADERS + 5))
    large = (("a", "v"), ("b", "v" * MAX_RESPONSE_HEADER_CHARS), ("c", "v"))

    assert response_result(_response(headers=many), 1).response_headers == many[:-5]
    assert response_result(_response(headers=large), 1).response_headers == (("a", "v"),)
