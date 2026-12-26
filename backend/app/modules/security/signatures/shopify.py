"""Shopify: ``X-Shopify-Hmac-SHA256: <base64 HMAC-SHA256(body)>`` with the app's secret.

shopify.dev, webhook HMAC verification. Shopify signs no timestamp: see
``BodyHmacVerifier`` on replays.
"""

import base64
import binascii
import hashlib

from app.modules.security.signatures.base import BodyHmacVerifier, SignatureProvider

SIGNATURE_HEADER = "x-shopify-hmac-sha256"
_DIGEST_BYTES = hashlib.sha256().digest_size


def _decode(value: str) -> bytes | None:
    """Strict standard base64 (padded, no whitespace or URL-safe characters).

    Unused trailing bits are not checked, so several strings can decode to one digest:
    never use the raw header value as an identity.
    """
    try:
        decoded = base64.b64decode(value.encode("ascii"), validate=True)
    except (binascii.Error, UnicodeEncodeError):
        return None
    return decoded if len(decoded) == _DIGEST_BYTES else None


def shopify_verifier() -> BodyHmacVerifier:
    return BodyHmacVerifier(SignatureProvider.SHOPIFY, SIGNATURE_HEADER, _decode)
