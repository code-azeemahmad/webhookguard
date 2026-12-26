"""Shared types for inbound signature verification (FR-19, ADR-021).

Adapters verify the exact raw body bytes against provider headers with constant-time
comparison. They are pure: no I/O, no clock reads (``now`` is passed in), and no logging.
Every call returns an outcome; only ``VERIFIED`` means the request is authentic.
"""

import hmac
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import NoReturn, Protocol

Headers = tuple[tuple[str, str], ...]


class SignatureProvider(StrEnum):
    """Stored with an endpoint's secrets (ADR-036): values are part of the data model."""

    STRIPE = "stripe"
    GITHUB = "github"
    SHOPIFY = "shopify"


class SignatureOutcome(StrEnum):
    """Why a request did or did not verify.

    Fail closed: for an endpoint configured with a provider, ``MISSING`` and ``EXPIRED`` are
    failures exactly like ``INVALID`` (otherwise omitting the header, or replaying an old
    genuine request, would bypass verification). The finer outcomes are for display and
    audit only; decide acceptance with ``accepted``.
    """

    VERIFIED = "verified"
    # The provider's signature header is absent.
    MISSING = "missing"
    # Present but malformed, ambiguous (repeated), or not matching.
    INVALID = "invalid"
    # Matches, but its signed timestamp is outside the tolerance (replay protection).
    EXPIRED = "expired"

    @property
    def accepted(self) -> bool:
        return self is SignatureOutcome.VERIFIED


class SigningSecret:
    """A provider's shared secret.

    Not a dataclass: its value must not escape through ``repr``/``str``, ``asdict``,
    ``vars`` or pickling, and it has no ``==`` (which would not be constant-time).
    """

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        if not value:
            raise ValueError("signing secret must not be empty")
        self._value = value

    @property
    def key(self) -> bytes:
        # Providers use the secret string as the HMAC key, as UTF-8 (Stripe: including the
        # whsec_ prefix).
        return self._value.encode("utf-8")

    def __repr__(self) -> str:
        return "SigningSecret('**********')"

    __str__ = __repr__

    def __reduce__(self) -> NoReturn:
        raise TypeError("SigningSecret cannot be pickled")


@dataclass(frozen=True)
class SignedRequest:
    """The parts of a captured request a signature covers: exact body and headers.

    ``headers`` are ``(name, value)`` pairs, as ingestion captures and stores them (ADR-020).
    """

    body: bytes
    headers: Headers

    def __post_init__(self) -> None:
        # A mapping or a list of names would unpack silently (e.g. "te" -> "t", "e").
        if not isinstance(self.headers, tuple) or not all(
            isinstance(pair, tuple)
            and len(pair) == 2  # noqa: PLR2004 - (name, value)
            and all(isinstance(part, str) for part in pair)
            for pair in self.headers
        ):
            raise TypeError("headers must be a tuple of (name, value) string pairs")


class SignatureVerifier(Protocol):
    """``now`` must be timezone-aware. When re-verifying a stored event, pass its
    ``received_at``: verifying "now" would report old Stripe events as ``EXPIRED``."""

    @property
    def provider(self) -> SignatureProvider: ...

    def verify(
        self, request: SignedRequest, secret: SigningSecret, now: datetime
    ) -> SignatureOutcome: ...


def require_aware(now: datetime) -> None:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")


def signature_header(headers: Headers, name: str) -> str | SignatureOutcome:
    """The single value of ``name`` (case-insensitive), else the outcome to return.

    A repeated signature header is never resolved by picking one copy: that would let a
    forged copy ride alongside a genuine one, depending on which is chosen.
    """
    wanted = name.lower()
    values = [value for key, value in headers if key.lower() == wanted]
    if not values:
        return SignatureOutcome.MISSING
    if len(values) > 1:
        return SignatureOutcome.INVALID
    return values[0]


def digests_match(expected: bytes, received: bytes) -> bool:
    return hmac.compare_digest(expected, received)


@dataclass(frozen=True)
class BodyHmacVerifier:
    """Providers that send ``HMAC-SHA256(secret, body)`` in one header, in some encoding.

    These sign no timestamp, so a verified request is authentic but not fresh: anyone who
    holds a genuine captured request can resend it. Deduplication on an unsigned delivery
    header (T022) gives idempotency, not replay protection.
    """

    provider: SignatureProvider
    header: str
    # Decodes the header value to the 32-byte digest, or None if malformed.
    decode: Callable[[str], bytes | None]

    def verify(
        self, request: SignedRequest, secret: SigningSecret, now: datetime
    ) -> SignatureOutcome:
        require_aware(now)
        value = signature_header(request.headers, self.header)
        if isinstance(value, SignatureOutcome):
            return value
        received = self.decode(value)
        if received is None:
            return SignatureOutcome.INVALID
        expected = hmac.new(secret.key, request.body, "sha256").digest()
        if digests_match(expected, received):
            return SignatureOutcome.VERIFIED
        return SignatureOutcome.INVALID
