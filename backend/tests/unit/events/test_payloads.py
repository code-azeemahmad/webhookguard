"""How captured data is shown: bounded, and without signatures or tokens (ADR-032)."""

import base64

import pytest

from app.modules.events.payloads import BODY_PREVIEW_BYTES, BodyOut, body_out, visible_headers


@pytest.mark.parametrize("body", [b"", b'{"n":1}', "zażółć 🎉".encode(), b"a\x00b"])
def test_utf8_body_is_shown_as_text(body: bytes) -> None:
    assert body_out(body, len(body)) == BodyOut(
        encoding="utf-8", content=body.decode(), size=len(body), truncated=False
    )


@pytest.mark.parametrize("body", [b"\xff\x00", b"ok\xc3"])  # the second ends inside a character
def test_other_body_is_shown_as_base64(body: bytes) -> None:
    shown = body_out(body, len(body))

    assert (shown.encoding, shown.truncated) == ("base64", False)
    assert base64.b64decode(shown.content) == body


def test_text_cut_inside_a_character_is_still_text() -> None:
    body = b"a" * (BODY_PREVIEW_BYTES - 1) + "é".encode()

    shown = body_out(body[:BODY_PREVIEW_BYTES], len(body))

    assert shown == BodyOut(
        encoding="utf-8",
        content="a" * (BODY_PREVIEW_BYTES - 1),
        size=BODY_PREVIEW_BYTES + 1,
        truncated=True,
    )


@pytest.mark.parametrize(
    "name",
    [
        "stripe-signature",
        "x-hub-signature-256",
        "x-shopify-hmac-sha256",
        "x-gitlab-token",
        "x_api_key",
        "x-auth-key",
        "x-access-key",
        "x-webhook-secret",
        "paypal-transmission-sig",
        "plaid-verification",
        "apikey",
        "X-ApiKey",
        "x-functions-key",
        "x-amz-credential",
        "x-passwd",
        "x-jwt-assertion",
        "x-trello-webhook",
        "x-airtable-content-mac",
    ],
)
def test_signature_and_token_values_are_hidden(name: str) -> None:
    assert visible_headers([[name, "s3"]]) == [(name, "[redacted]")]


def test_other_headers_are_shown_in_order_with_duplicates() -> None:
    stored = [
        ["x-tag", "b"],
        ["x-github-delivery", "1"],
        ["x-tag", "a"],
        ["idempotency-key", "k"],
        ["x-design", "d"],
    ]

    assert visible_headers(stored) == [tuple(pair) for pair in stored]


def test_secret_fields_of_the_body_are_hidden() -> None:
    body = b'{"password":"zz9","n":1}'

    shown = body_out(body, len(body), "application/json")

    assert (shown.content, shown.size) == ('{"password":"[redacted]","n":1}', len(body))


def test_a_form_body_is_read_as_one() -> None:
    shown = body_out(b"a=1&password=zz9", 16, "application/x-www-form-urlencoded")

    assert shown.content == "a=1&password=[redacted]"


def test_an_invalid_byte_does_not_reveal_the_secrets_around_it() -> None:
    body = b'{"name":"Jos\xe9","password":"zz9\xe9"}'

    shown = body_out(body, len(body), "application/json")

    assert shown.encoding == "base64"
    assert base64.b64decode(shown.content) == b'{"name":"Jos\xe9","password":"[redacted]"}'
