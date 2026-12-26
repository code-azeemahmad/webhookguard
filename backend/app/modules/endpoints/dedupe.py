"""Endpoint dedupe settings: validation shared by the API schema and the service (ADR-022)."""

import re
from dataclasses import dataclass

from app.modules.endpoints.models import DEDUPE_HEADER_MAX_LENGTH, DedupeStrategy
from app.modules.ingestion.request_capture import is_stored_header

# RFC 9110 field-name token.
_HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9a-z-]+")

# Headers that cannot identify a delivery (ADR-022): signatures are derived from the body,
# so keying on them makes identical payloads duplicates (FR-08, ADR-021); representation
# and client headers are shared by many deliveries, so every event after the first would
# be dropped.
UNSUITABLE_DEDUPE_HEADERS = frozenset(
    {
        "stripe-signature",
        "x-hub-signature",
        "x-hub-signature-256",
        "x-shopify-hmac-sha256",
        "content-type",
        "content-encoding",
        "content-language",
        "user-agent",
        "accept",
        "accept-encoding",
        "accept-language",
        "date",
    }
)


class InvalidDedupeSettingsError(ValueError):
    pass


@dataclass(frozen=True)
class DedupeSettings:
    strategy: DedupeStrategy
    header: str | None = None


def validate_dedupe(strategy: str, header: str | None) -> DedupeSettings:
    """A header name is required for, and only allowed with, the "header" strategy."""
    try:
        valid_strategy = DedupeStrategy(strategy)
    except ValueError:
        options = ", ".join(s.value for s in DedupeStrategy)
        raise InvalidDedupeSettingsError(f"dedupe_strategy must be one of: {options}.") from None
    if valid_strategy is not DedupeStrategy.HEADER:
        if header is not None:
            raise InvalidDedupeSettingsError(
                "dedupe_header is only allowed with dedupe_strategy 'header'."
            )
        return DedupeSettings(valid_strategy)
    if header is None:
        raise InvalidDedupeSettingsError("dedupe_strategy 'header' requires dedupe_header.")
    name = header.lower()
    if len(name) > DEDUPE_HEADER_MAX_LENGTH or not _HEADER_NAME.fullmatch(name):
        raise InvalidDedupeSettingsError(
            f"dedupe_header must be a header name of at most {DEDUPE_HEADER_MAX_LENGTH} characters."
        )
    if not is_stored_header(name):
        # Credentials, hop-by-hop and proxy-set headers are never kept (ADR-020).
        raise InvalidDedupeSettingsError("dedupe_header names a header that is not captured.")
    if name in UNSUITABLE_DEDUPE_HEADERS:
        raise InvalidDedupeSettingsError(
            "dedupe_header must identify a single delivery; signature, content and client "
            "headers do not."
        )
    return DedupeSettings(valid_strategy, name)
