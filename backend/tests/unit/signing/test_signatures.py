"""Signatures on outgoing webhooks (T042, ADR-034)."""

import base64
import hashlib
import hmac

from app.modules.signing.secrets import SECRET_BYTES, display_secret, generate_secret
from app.modules.signing.signatures import signature_headers


def test_signature_matches_an_independent_reference() -> None:
    # The Standard Webhooks sample input; the expected value was computed with openssl.
    key = base64.b64decode("MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw")

    headers = signature_headers(
        [key], "msg_p5jXN8AQM9LWM0D4loKWxJek", 1614265330, b'{"test": 2432232314}'
    )

    assert headers == (
        ("X-WebhookGuard-Timestamp", "1614265330"),
        ("X-WebhookGuard-Signature", "v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE="),
    )


def test_every_secret_signs_the_exact_bytes_in_order() -> None:
    body = b"\x00\xff not json"

    signature = dict(signature_headers([b"new" * 8, b"old" * 8], "id", 7, body))[
        "X-WebhookGuard-Signature"
    ]

    expected = [
        base64.b64encode(hmac.new(key, b"id.7." + body, hashlib.sha256).digest()).decode()
        for key in (b"new" * 8, b"old" * 8)
    ]
    assert signature == f"v1,{expected[0]} v1,{expected[1]}"


def test_secrets_are_random_and_shown_in_the_standard_form() -> None:
    first, second = generate_secret(), generate_secret()

    assert first != second and len(first) == SECRET_BYTES == 32
    shown = display_secret(first)
    assert shown.startswith("whsec_")
    assert base64.b64decode(shown.removeprefix("whsec_"), validate=True) == first
