"""Signature headers of outgoing webhooks (ADR-034). Pure functions.

The signed content and the signature format are those of Standard Webhooks 1.0. The header names
are ours: some providers send ``webhook-*`` headers themselves, and those are forwarded.
"""

import base64
import hmac
from collections.abc import Sequence

TIMESTAMP_HEADER = "X-WebhookGuard-Timestamp"
SIGNATURE_HEADER = "X-WebhookGuard-Signature"
_VERSION = "v1"


def signature_headers(
    keys: Sequence[bytes], message_id: str, timestamp: int, body: bytes
) -> tuple[tuple[str, str], ...]:
    """One signature per key, so receivers can change secrets while two are valid."""
    content = f"{message_id}.{timestamp}.".encode() + body
    signatures = (base64.b64encode(hmac.digest(key, content, "sha256")).decode() for key in keys)
    return (
        (TIMESTAMP_HEADER, str(timestamp)),
        (SIGNATURE_HEADER, " ".join(f"{_VERSION},{signature}" for signature in signatures)),
    )
