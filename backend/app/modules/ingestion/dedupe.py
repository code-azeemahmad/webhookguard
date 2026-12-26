"""Dedupe key extraction (FR-08, ADR-022).

Keys come only from an explicitly configured source; identical payloads are never
duplicates by themselves. Keys are namespaced by their source, so changing an endpoint's
strategy never matches keys taken from somewhere else. Verified requests have a namespace of
their own: a forgery stored before the endpoint checked signatures cannot make a genuine event
a duplicate (ADR-036).
"""

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from app.modules.endpoints.models import DedupeStrategy
from app.modules.events.models import DedupeOutcome
from app.modules.ingestion.request_capture import CapturedRequest

MAX_RAW_VALUE_LENGTH = 200
DIGEST_MARKER = "sha256:"
PRESET_HEADERS = {
    DedupeStrategy.GITHUB: "x-github-delivery",
    DedupeStrategy.SHOPIFY: "x-shopify-webhook-id",
}
STRIPE_ID_FIELD = "id"
VERIFIED_NAMESPACE = "verified"


@dataclass(frozen=True)
class DedupeKey:
    outcome: DedupeOutcome
    key: str | None


_MISSING = DedupeKey(DedupeOutcome.MISSING, None)


def _bounded(namespace: str, value: str) -> str:
    """Short printable-ASCII values are kept as-is (readable in the dashboard); anything
    else, including values that look like a digest, is stored as a digest."""
    printable = value.isascii() and value.isprintable()
    if printable and len(value) <= MAX_RAW_VALUE_LENGTH and not value.startswith(DIGEST_MARKER):
        return f"{namespace}:{value}"
    digest = hashlib.sha256(value.encode("utf-8", "surrogatepass")).hexdigest()
    return f"{namespace}:{DIGEST_MARKER}{digest}"


def _single_header(request: CapturedRequest, name: str) -> str | None:
    values = [value for key, value in request.headers if key.lower() == name]
    # Absent, repeated (ambiguous) or empty: no key.
    return values[0] if len(values) == 1 and values[0] else None


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON object key")
    return result


def _stripe_event_id(body: bytes) -> str | None:
    """Top-level ``id`` of a JSON object. Read only; the stored body is never rewritten."""
    try:
        # Strict UTF-8 (RFC 8259); json.loads(bytes) would also guess UTF-16/32.
        document = json.loads(body.decode("utf-8"), object_pairs_hook=_reject_duplicate_keys)
    except (ValueError, RecursionError):  # not UTF-8 or JSON, ambiguous, too deep
        return None
    if not isinstance(document, dict):
        return None
    event_id = document.get(STRIPE_ID_FIELD)
    return event_id if isinstance(event_id, str) and event_id else None


def dedupe_key(
    strategy: DedupeStrategy,
    header: str | None,
    request: CapturedRequest,
    *,
    verified: bool = False,
) -> DedupeKey:
    if strategy is DedupeStrategy.NONE:
        return DedupeKey(DedupeOutcome.DISABLED, None)
    if strategy is DedupeStrategy.STRIPE:
        value = _stripe_event_id(request.body)
        namespace = strategy.value
    elif strategy is DedupeStrategy.HEADER:
        if header is None:  # excluded by a CHECK constraint
            raise ValueError("header strategy needs a header name")
        value = _single_header(request, header)
        namespace = f"{strategy.value}:{header}"
    else:
        value = _single_header(request, PRESET_HEADERS[strategy])
        namespace = strategy.value
    if value is None:
        return _MISSING
    if verified:
        namespace = f"{VERIFIED_NAMESPACE}:{namespace}"
    return DedupeKey(DedupeOutcome.KEYED, _bounded(namespace, value))
