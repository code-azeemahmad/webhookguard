"""Stripe: ``Stripe-Signature: t=<unix>,v1=<hex>[,v1=<hex>…]`` (docs.stripe.com/webhooks).

The signed payload is ``"{t}." + body``. Any ``v1`` may match (several are sent while a
rolled secret is still active); ``v0`` and debug elements are ignored. The timestamp must be
within the tolerance in either direction, which bounds replays of a captured request (and
makes our clock's accuracy an operational dependency).

Parsing is stricter than Stripe's libraries: any malformed or ambiguous element (no ``=``,
a bad ``v1``, a second ``t``, a ``t``/``v1`` key with stray whitespace or case) invalidates
the whole header rather than being skipped.
"""

import hashlib
import hmac
import re
from datetime import datetime, timedelta

from app.modules.security.signatures.base import (
    SignatureOutcome,
    SignatureProvider,
    SignedRequest,
    SigningSecret,
    digests_match,
    require_aware,
    signature_header,
)

SIGNATURE_HEADER = "stripe-signature"
DEFAULT_TOLERANCE_SECONDS = 300  # Stripe's libraries' default
# Stripe sends one v1 per active secret; anything beyond a few is not a real header.
MAX_V1_SIGNATURES = 8
_HEX_DIGEST = re.compile(r"[0-9a-fA-F]{64}")
# Canonical decimal (no leading zeros), so the signed text and the parsed value agree.
_TIMESTAMP = re.compile(r"0|[1-9][0-9]{0,11}")
_SIGNED_KEYS = frozenset({"t", "v1"})


def _parse(value: str) -> tuple[str, list[bytes]] | None:
    """(timestamp text, v1 digests), or None if the header is malformed or ambiguous."""
    timestamps: list[str] = []
    signatures: list[bytes] = []
    for element in value.split(","):
        key, sep, item = element.partition("=")
        if not sep:
            return None
        if key == "t":
            timestamps.append(item)
        elif key == "v1":
            if not _HEX_DIGEST.fullmatch(item):
                return None
            signatures.append(bytes.fromhex(item))
        elif key.strip().lower() in _SIGNED_KEYS:
            return None  # e.g. " t=" from merged duplicate headers
    if len(timestamps) != 1 or not _TIMESTAMP.fullmatch(timestamps[0]):
        return None
    if not signatures or len(signatures) > MAX_V1_SIGNATURES:
        return None
    return timestamps[0], signatures


class StripeVerifier:
    provider = SignatureProvider.STRIPE

    def __init__(self, tolerance: timedelta = timedelta(seconds=DEFAULT_TOLERANCE_SECONDS)):
        if tolerance <= timedelta(0):
            raise ValueError("tolerance must be positive")
        self._tolerance_seconds = tolerance.total_seconds()

    def verify(
        self, request: SignedRequest, secret: SigningSecret, now: datetime
    ) -> SignatureOutcome:
        require_aware(now)
        value = signature_header(request.headers, SIGNATURE_HEADER)
        if isinstance(value, SignatureOutcome):
            return value
        parsed = _parse(value)
        if parsed is None:
            return SignatureOutcome.INVALID
        timestamp, signatures = parsed

        signed_payload = timestamp.encode("ascii") + b"." + request.body
        expected = hmac.new(secret.key, signed_payload, hashlib.sha256).digest()
        # Compare against every candidate (no early exit) so timing does not reveal which.
        matched = False
        for candidate in signatures:
            matched |= digests_match(expected, candidate)
        if not matched:
            return SignatureOutcome.INVALID
        # Only a genuine signature reveals whether its timestamp is stale. Plain numbers:
        # any parsed timestamp compares without datetime range errors.
        if abs(now.timestamp() - int(timestamp)) > self._tolerance_seconds:
            return SignatureOutcome.EXPIRED
        return SignatureOutcome.VERIFIED
