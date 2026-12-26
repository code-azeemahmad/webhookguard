"""Inbound signature adapters: Stripe, GitHub, Shopify (T021, ADR-021).

Reference values were computed independently with ``openssl dgst -sha256 -hmac``; the GitHub
one is the published example from GitHub's "Validating webhook deliveries" guide.
"""

import base64
import hashlib
import hmac
import pickle
from datetime import UTC, datetime, timedelta

import pytest

from app.modules.security.signatures import (
    SignatureOutcome,
    SignatureProvider,
    SignedRequest,
    SigningSecret,
    get_verifier,
)
from app.modules.security.signatures.stripe import DEFAULT_TOLERANCE_SECONDS, StripeVerifier

GITHUB_SECRET = SigningSecret("It's a Secret to Everybody")
GITHUB_BODY = b"Hello, World!"
GITHUB_SIGNATURE = "sha256=757107ea0eb2509fc211221cce984b8a37570b6d7586c22c46f4379c8b043e17"

STRIPE_SECRET = SigningSecret("whsec_test_secret")
STRIPE_TIMESTAMP = 1798765432
STRIPE_BODY = b'{"id":"evt_1","object":"event"}'
STRIPE_V1 = "c19455b612e5ebf2258265dbd7a368af3ad0c5153f17b3ba477fc06a30224e26"
STRIPE_NOW = datetime.fromtimestamp(STRIPE_TIMESTAMP, UTC)

SHOPIFY_SECRET = SigningSecret("shpss_test_secret")
SHOPIFY_BODY = '{"id":1,"note":"café"}'.encode()
SHOPIFY_SIGNATURE = "sKJLII/iwUWIsRXTBVj3YofPVdZUalx9WMu6LAaSeXs="

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
OTHER_SECRET = SigningSecret("not-the-secret")


def _request(body: bytes, *headers: tuple[str, str]) -> SignedRequest:
    return SignedRequest(body=body, headers=tuple(headers))


def _verify(
    provider: SignatureProvider,
    request: SignedRequest,
    secret: SigningSecret,
    now: datetime = NOW,
) -> SignatureOutcome:
    return get_verifier(provider).verify(request, secret, now)


def _flip_last_byte(body: bytes) -> bytes:
    return body[:-1] + bytes([body[-1] ^ 1])


# --- registry and secret handling -------------------------------------------------------


def test_every_provider_has_a_verifier() -> None:
    for provider in SignatureProvider:
        assert get_verifier(provider).provider is provider


def test_provider_values_are_stable() -> None:
    # Stored in endpoint configuration (T041): renaming one is a data migration.
    assert {p.value for p in SignatureProvider} == {"stripe", "github", "shopify"}


def test_signing_secret_never_appears_in_repr_or_str() -> None:
    secret = SigningSecret("whsec_supersecret")
    assert "supersecret" not in repr(secret)
    assert "supersecret" not in str(secret)


def test_empty_signing_secret_is_refused() -> None:
    with pytest.raises(ValueError, match="empty"):
        SigningSecret("")


# --- GitHub ------------------------------------------------------------------------------


def test_github_published_example_verifies() -> None:
    request = _request(GITHUB_BODY, ("x-hub-signature-256", GITHUB_SIGNATURE))
    assert _verify(SignatureProvider.GITHUB, request, GITHUB_SECRET) is SignatureOutcome.VERIFIED


@pytest.mark.parametrize(
    ("body", "secret"),
    [(_flip_last_byte(GITHUB_BODY), GITHUB_SECRET), (GITHUB_BODY, OTHER_SECRET)],
    ids=["tampered-body", "wrong-secret"],
)
def test_github_mismatch_is_invalid(body: bytes, secret: SigningSecret) -> None:
    request = _request(body, ("x-hub-signature-256", GITHUB_SIGNATURE))
    assert _verify(SignatureProvider.GITHUB, request, secret) is SignatureOutcome.INVALID


def test_github_without_signature_header_is_missing() -> None:
    # The legacy SHA-1 header is never accepted on its own.
    request = _request(GITHUB_BODY, ("x-hub-signature", "sha1=" + "0" * 40))
    assert _verify(SignatureProvider.GITHUB, request, GITHUB_SECRET) is SignatureOutcome.MISSING


@pytest.mark.parametrize(
    "value",
    [
        GITHUB_SIGNATURE.removeprefix("sha256="),  # no scheme
        "sha1=" + GITHUB_SIGNATURE.removeprefix("sha256="),  # wrong scheme
        GITHUB_SIGNATURE[:-2],  # truncated
        GITHUB_SIGNATURE + "00",  # too long
        GITHUB_SIGNATURE[:-1] + "g",  # not hex
        "SHA256=" + GITHUB_SIGNATURE.removeprefix("sha256="),  # scheme is case-sensitive
        "",
    ],
)
def test_github_malformed_signature_is_invalid(value: str) -> None:
    request = _request(GITHUB_BODY, ("x-hub-signature-256", value))
    assert _verify(SignatureProvider.GITHUB, request, GITHUB_SECRET) is SignatureOutcome.INVALID


def test_github_uppercase_hex_digest_verifies() -> None:
    upper = "sha256=" + GITHUB_SIGNATURE.removeprefix("sha256=").upper()
    request = _request(GITHUB_BODY, ("x-hub-signature-256", upper))
    assert _verify(SignatureProvider.GITHUB, request, GITHUB_SECRET) is SignatureOutcome.VERIFIED


def test_github_header_name_lookup_is_case_insensitive() -> None:
    request = _request(GITHUB_BODY, ("X-Hub-Signature-256", GITHUB_SIGNATURE))
    assert _verify(SignatureProvider.GITHUB, request, GITHUB_SECRET) is SignatureOutcome.VERIFIED


@pytest.mark.parametrize(
    ("provider", "body", "secret", "header"),
    [
        (
            SignatureProvider.GITHUB,
            GITHUB_BODY,
            GITHUB_SECRET,
            ("x-hub-signature-256", GITHUB_SIGNATURE),
        ),
        (
            SignatureProvider.SHOPIFY,
            SHOPIFY_BODY,
            SHOPIFY_SECRET,
            ("x-shopify-hmac-sha256", SHOPIFY_SIGNATURE),
        ),
        (
            SignatureProvider.STRIPE,
            STRIPE_BODY,
            STRIPE_SECRET,
            ("stripe-signature", f"t={STRIPE_TIMESTAMP},v1={STRIPE_V1}"),
        ),
    ],
)
def test_repeated_signature_header_is_invalid_even_if_one_matches(
    provider: SignatureProvider, body: bytes, secret: SigningSecret, header: tuple[str, str]
) -> None:
    valid = _request(body, header)
    assert _verify(provider, valid, secret, STRIPE_NOW) is SignatureOutcome.VERIFIED
    doubled = _request(body, header, (header[0].upper(), header[1]))
    assert _verify(provider, doubled, secret, STRIPE_NOW) is SignatureOutcome.INVALID


# --- Shopify -----------------------------------------------------------------------------


def test_shopify_reference_signature_verifies() -> None:
    request = _request(SHOPIFY_BODY, ("x-shopify-hmac-sha256", SHOPIFY_SIGNATURE))
    assert _verify(SignatureProvider.SHOPIFY, request, SHOPIFY_SECRET) is SignatureOutcome.VERIFIED


@pytest.mark.parametrize(
    ("body", "secret"),
    [(_flip_last_byte(SHOPIFY_BODY), SHOPIFY_SECRET), (SHOPIFY_BODY, OTHER_SECRET)],
    ids=["tampered-body", "wrong-secret"],
)
def test_shopify_mismatch_is_invalid(body: bytes, secret: SigningSecret) -> None:
    request = _request(body, ("x-shopify-hmac-sha256", SHOPIFY_SIGNATURE))
    assert _verify(SignatureProvider.SHOPIFY, request, secret) is SignatureOutcome.INVALID


def test_shopify_without_signature_header_is_missing() -> None:
    request = _request(SHOPIFY_BODY, ("x-shopify-topic", "orders/create"))
    assert _verify(SignatureProvider.SHOPIFY, request, SHOPIFY_SECRET) is SignatureOutcome.MISSING


@pytest.mark.parametrize(
    "value",
    [
        SHOPIFY_SIGNATURE.rstrip("="),  # unpadded
        SHOPIFY_SIGNATURE[:-4] + "!!!=",  # not base64
        SHOPIFY_SIGNATURE.replace("/", "_"),  # URL-safe alphabet
        "AAAA",  # decodes, wrong length
        " " + SHOPIFY_SIGNATURE,
        "",
    ],
)
def test_shopify_malformed_signature_is_invalid(value: str) -> None:
    request = _request(SHOPIFY_BODY, ("x-shopify-hmac-sha256", value))
    assert _verify(SignatureProvider.SHOPIFY, request, SHOPIFY_SECRET) is SignatureOutcome.INVALID


# --- Stripe ------------------------------------------------------------------------------


def _stripe_header(*parts: str) -> tuple[str, str]:
    return ("stripe-signature", ",".join(parts))


def _stripe(header: tuple[str, str], now: datetime = STRIPE_NOW) -> SignatureOutcome:
    return _verify(SignatureProvider.STRIPE, _request(STRIPE_BODY, header), STRIPE_SECRET, now)


def test_stripe_reference_signature_verifies() -> None:
    header = _stripe_header(f"t={STRIPE_TIMESTAMP}", f"v1={STRIPE_V1}")
    assert _stripe(header) is SignatureOutcome.VERIFIED


def test_stripe_any_v1_may_match_and_other_schemes_are_ignored() -> None:
    header = _stripe_header(
        f"t={STRIPE_TIMESTAMP}",
        "v1=" + "0" * 64,  # e.g. the rolled-over secret's signature
        f"v0={STRIPE_V1}",
        f"v1={STRIPE_V1}",
        "secret=whsec_...",  # debug metadata
    )
    assert _stripe(header) is SignatureOutcome.VERIFIED


@pytest.mark.parametrize("position", [0, 1, 2])
def test_stripe_valid_v1_may_be_in_any_position(position: int) -> None:
    signatures = [f"v1={'0' * 64}", f"v1={'1' * 64}"]
    signatures.insert(position, f"v1={STRIPE_V1}")
    assert _stripe(_stripe_header(f"t={STRIPE_TIMESTAMP}", *signatures)) is (
        SignatureOutcome.VERIFIED
    )


def test_stripe_v0_alone_is_not_accepted() -> None:
    assert _stripe(_stripe_header(f"t={STRIPE_TIMESTAMP}", f"v0={STRIPE_V1}")) is (
        SignatureOutcome.INVALID
    )


@pytest.mark.parametrize(
    ("body", "secret"),
    [(_flip_last_byte(STRIPE_BODY), STRIPE_SECRET), (STRIPE_BODY, OTHER_SECRET)],
    ids=["tampered-body", "wrong-secret"],
)
def test_stripe_mismatch_is_invalid(body: bytes, secret: SigningSecret) -> None:
    request = _request(body, _stripe_header(f"t={STRIPE_TIMESTAMP}", f"v1={STRIPE_V1}"))
    outcome = _verify(SignatureProvider.STRIPE, request, secret, STRIPE_NOW)
    assert outcome is SignatureOutcome.INVALID


def test_stripe_timestamp_is_part_of_the_signed_payload() -> None:
    header = _stripe_header(f"t={STRIPE_TIMESTAMP + 1}", f"v1={STRIPE_V1}")
    assert _stripe(header) is SignatureOutcome.INVALID


def test_stripe_without_signature_header_is_missing() -> None:
    request = _request(STRIPE_BODY, ("content-type", "application/json"))
    outcome = _verify(SignatureProvider.STRIPE, request, STRIPE_SECRET, STRIPE_NOW)
    assert outcome is SignatureOutcome.MISSING


@pytest.mark.parametrize(
    "parts",
    [
        (f"v1={STRIPE_V1}",),  # no timestamp
        (f"t={STRIPE_TIMESTAMP}",),  # no signature
        ("t=abc", f"v1={STRIPE_V1}"),
        ("t=-1", f"v1={STRIPE_V1}"),
        (f"t={STRIPE_TIMESTAMP}", f"t={STRIPE_TIMESTAMP}", f"v1={STRIPE_V1}"),  # ambiguous
        (f"t={STRIPE_TIMESTAMP}", f"v1={STRIPE_V1[:-1]}"),  # odd-length hex
        (f"t={STRIPE_TIMESTAMP}", f"v1={STRIPE_V1[:-1]}z"),
        (f"t={STRIPE_TIMESTAMP}", "v1"),  # no '='
        ("",),
    ],
)
def test_stripe_malformed_header_is_invalid(parts: tuple[str, ...]) -> None:
    assert _stripe(_stripe_header(*parts)) is SignatureOutcome.INVALID


@pytest.mark.parametrize(
    ("offset", "outcome"),
    [
        (DEFAULT_TOLERANCE_SECONDS, SignatureOutcome.VERIFIED),
        (-DEFAULT_TOLERANCE_SECONDS, SignatureOutcome.VERIFIED),
        (DEFAULT_TOLERANCE_SECONDS + 1, SignatureOutcome.EXPIRED),  # replayed later
        (-DEFAULT_TOLERANCE_SECONDS - 1, SignatureOutcome.EXPIRED),  # from the future
    ],
)
def test_stripe_timestamp_tolerance(offset: int, outcome: SignatureOutcome) -> None:
    header = _stripe_header(f"t={STRIPE_TIMESTAMP}", f"v1={STRIPE_V1}")
    assert _stripe(header, STRIPE_NOW + timedelta(seconds=offset)) is outcome


def test_stripe_expired_is_reported_only_for_a_valid_signature() -> None:
    header = _stripe_header(f"t={STRIPE_TIMESTAMP}", "v1=" + "0" * 64)
    assert _stripe(header, STRIPE_NOW + timedelta(days=1)) is SignatureOutcome.INVALID


def test_stripe_tolerance_is_configurable() -> None:
    request = _request(STRIPE_BODY, _stripe_header(f"t={STRIPE_TIMESTAMP}", f"v1={STRIPE_V1}"))
    strict = StripeVerifier(tolerance=timedelta(seconds=10))
    later = STRIPE_NOW + timedelta(seconds=11)
    assert strict.verify(request, STRIPE_SECRET, later) is SignatureOutcome.EXPIRED


def test_stripe_rejects_a_non_positive_tolerance() -> None:
    with pytest.raises(ValueError, match="tolerance"):
        StripeVerifier(tolerance=timedelta(0))


@pytest.mark.parametrize(("count", "outcome"), [(8, "verified"), (9, "invalid")])
def test_stripe_checks_at_most_eight_signatures(count: int, outcome: str) -> None:
    decoys = [f"v1={'0' * 64}"] * (count - 1)
    header = _stripe_header(f"t={STRIPE_TIMESTAMP}", *decoys, f"v1={STRIPE_V1}")
    assert _stripe(header) is SignatureOutcome(outcome)


@pytest.mark.parametrize(
    "parts",
    [
        (f"t={STRIPE_TIMESTAMP}", f"v1={STRIPE_V1}", "v1=nothex"),  # malformed beside valid
        (f"t={STRIPE_TIMESTAMP}", f"v1={STRIPE_V1}", f" t={STRIPE_TIMESTAMP}"),  # merged dup
        (f"T={STRIPE_TIMESTAMP}", f"v1={STRIPE_V1}"),
        (f"t={STRIPE_TIMESTAMP}", f" v1={STRIPE_V1}"),
        (f"t=0{STRIPE_TIMESTAMP}", f"v1={STRIPE_V1}"),  # non-canonical timestamp
    ],
)
def test_stripe_ambiguous_elements_invalidate_the_header(parts: tuple[str, ...]) -> None:
    assert _stripe(_stripe_header(*parts)) is SignatureOutcome.INVALID


def test_stripe_uppercase_hex_verifies() -> None:
    header = _stripe_header(f"t={STRIPE_TIMESTAMP}", f"v1={STRIPE_V1.upper()}")
    assert _stripe(header) is SignatureOutcome.VERIFIED


def test_stripe_tolerance_is_exact_below_one_second() -> None:
    header = _stripe_header(f"t={STRIPE_TIMESTAMP}", f"v1={STRIPE_V1}")
    later = STRIPE_NOW + timedelta(seconds=DEFAULT_TOLERANCE_SECONDS, milliseconds=500)
    assert _stripe(header, later) is SignatureOutcome.EXPIRED


def test_stripe_out_of_range_timestamp_with_a_valid_mac_is_expired_not_an_error() -> None:
    timestamp = "999999999999"  # beyond datetime's range
    mac = hmac.new(STRIPE_SECRET.key, f"{timestamp}.".encode() + STRIPE_BODY, hashlib.sha256)
    header = _stripe_header(f"t={timestamp}", f"v1={mac.hexdigest()}")
    assert _stripe(header) is SignatureOutcome.EXPIRED


@pytest.mark.parametrize("provider", list(SignatureProvider))
def test_naive_now_is_refused_before_any_work(provider: SignatureProvider) -> None:
    request = _request(b"{}", ("content-type", "application/json"))
    with pytest.raises(ValueError, match="timezone-aware"):
        get_verifier(provider).verify(request, STRIPE_SECRET, datetime(2026, 12, 9))  # noqa: DTZ001


def test_only_verified_is_accepted() -> None:
    assert {o for o in SignatureOutcome if o.accepted} == {SignatureOutcome.VERIFIED}


def test_signing_secret_does_not_escape_through_pickle_vars_or_equality() -> None:
    secret = SigningSecret("whsec_supersecret")
    with pytest.raises(TypeError):
        pickle.dumps(secret)
    with pytest.raises(TypeError):
        vars(secret)
    assert secret != SigningSecret("whsec_supersecret")  # identity only, no string compare


@pytest.mark.parametrize(
    "headers",
    [{"stripe-signature": "x"}, ("te",), (("a", "b", "c"),), (("a", 1),), [("a", "b")]],
)
def test_signed_request_requires_name_value_pairs(headers: object) -> None:
    with pytest.raises(TypeError, match="pairs"):
        SignedRequest(body=b"", headers=headers)  # type: ignore[arg-type]


# --- exact bytes -------------------------------------------------------------------------


@pytest.mark.parametrize("provider", list(SignatureProvider))
def test_verification_uses_exact_bytes_not_a_decoded_form(provider: SignatureProvider) -> None:
    """Non-UTF-8 bytes and a trailing newline are signed as-is."""
    body = b'{"a":"\xff\xfe"}\n'
    secret = SigningSecret("s3cret")
    mac = hmac.new(b"s3cret", body, hashlib.sha256)
    headers = {
        SignatureProvider.GITHUB: ("x-hub-signature-256", "sha256=" + mac.hexdigest()),
        SignatureProvider.SHOPIFY: ("x-shopify-hmac-sha256", _b64(mac.digest())),
        SignatureProvider.STRIPE: (
            "stripe-signature",
            f"t={int(NOW.timestamp())},v1="
            + hmac.new(
                b"s3cret", f"{int(NOW.timestamp())}.".encode() + body, hashlib.sha256
            ).hexdigest(),
        ),
    }
    assert _verify(provider, _request(body, headers[provider]), secret) is (
        SignatureOutcome.VERIFIED
    )
    stripped = _request(body.rstrip(b"\n"), headers[provider])
    assert _verify(provider, stripped, secret) is SignatureOutcome.INVALID


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()
