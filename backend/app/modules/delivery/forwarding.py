"""What a delivery sends, and what is kept of the answer (T032, ADR-028). Pure functions."""

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import timedelta

from app.common.clock import utc_now
from app.common.encryption import EncryptedValue
from app.modules.delivery.models import RESPONSE_EXCERPT_BYTES
from app.modules.delivery.retries import retry_after
from app.modules.delivery.transport import FailureKind, OutboundResponse
from app.modules.ingestion.request_capture import CREDENTIAL_HEADERS, header_key

Headers = tuple[tuple[str, str], ...]

EVENT_ID_HEADER = "X-WebhookGuard-Event-Id"
GENERATION_HEADER = "X-WebhookGuard-Generation"
ATTEMPT_HEADER = "X-WebhookGuard-Attempt"
_OWN_HEADER_PREFIX = "x-webhookguard-"

HTTP_STATUS_ERROR = "http_status"  # the destination answered, but not with 2xx
WORKER_LOST_ERROR = "worker_lost"
SIGNING_ERROR = "signing_unavailable"  # not sent: a signing secret cannot be decrypted
LOOP_ERROR = "loop_detected"  # not sent: the event is itself a WebhookGuard delivery
# Response headers that must never be stored: they carry sessions or credentials.
_SECRET_RESPONSE_HEADERS = CREDENTIAL_HEADERS | {"set-cookie", "set-cookie2"}
MAX_RESPONSE_HEADERS = 50
MAX_RESPONSE_HEADER_CHARS = 8192  # names and values together


@dataclass(frozen=True)
class StoredSigningSecret:
    """Still encrypted, with the context it must be decrypted in (ADR-034)."""

    value: EncryptedValue
    context: bytes


@dataclass(frozen=True)
class OutboundWebhook:
    """One captured event, ready to send."""

    url: str  # may contain secrets: never log it
    query_string: str
    headers: Headers
    body: bytes
    timeout_seconds: int
    loops: bool = False  # it came from WebhookGuard: sending it could go on forever
    signing_secrets: tuple[StoredSigningSecret, ...] = ()  # empty: the endpoint does not sign


@dataclass(frozen=True)
class AttemptResult:
    """The outcome of one attempt, bounded and safe to store."""

    duration_ms: int
    error_type: str | None = None  # None: delivered
    http_status_code: int | None = None
    response_headers: Headers | None = None
    response_body_excerpt: str | None = None
    retry_after: timedelta | None = None  # the wait the destination asked for; not stored

    @property
    def last_error(self) -> str | None:
        """Short form for the event, e.g. ``http_503`` or ``timeout``."""
        if self.error_type == HTTP_STATUS_ERROR:
            return f"http_{self.http_status_code}"
        return self.error_type


def forwarded_headers(
    stored: Iterable[Iterable[str]], event_id: uuid.UUID, generation: int, attempt_number: int
) -> Headers:
    """Every stored header, plus ours. A provider cannot set ours: receivers rely on them."""
    pairs = ((name, value) for name, value in stored)
    kept = tuple(pair for pair in pairs if not header_key(pair[0]).startswith(_OWN_HEADER_PREFIX))
    return (
        *kept,
        (EVENT_ID_HEADER, str(event_id)),
        (GENERATION_HEADER, str(generation)),
        (ATTEMPT_HEADER, str(attempt_number)),
    )


def is_own_delivery(stored: Iterable[Iterable[str]]) -> bool:
    """Whether the captured request was sent by WebhookGuard, so that a destination which is a
    capture URL cannot send events round in circles, directly or through other endpoints."""
    return any(header_key(name) == EVENT_ID_HEADER.lower() for name, _ in stored)


def failure_result(kind: FailureKind, duration_ms: int) -> AttemptResult:
    return AttemptResult(duration_ms=duration_ms, error_type=kind.value)


def response_result(response: OutboundResponse, duration_ms: int) -> AttemptResult:
    """Only 2xx is a success (FR-12); redirects are not followed, so 3xx is a failure."""
    delivered = 200 <= response.status_code < 300  # noqa: PLR2004
    return AttemptResult(
        duration_ms=duration_ms,
        error_type=None if delivered else HTTP_STATUS_ERROR,
        http_status_code=response.status_code,
        response_headers=_storable_headers(response.headers),
        response_body_excerpt=_text(
            response.body[:RESPONSE_EXCERPT_BYTES].decode(errors="replace")
        ),
        retry_after=None if delivered else retry_after(response.headers, utc_now()),
    )


def _storable_headers(headers: Headers) -> Headers:
    kept: list[tuple[str, str]] = []
    size = 0
    for name, value in headers:
        if header_key(name) in _SECRET_RESPONSE_HEADERS:
            continue
        size += len(name) + len(value)
        if len(kept) == MAX_RESPONSE_HEADERS or size > MAX_RESPONSE_HEADER_CHARS:
            break
        kept.append((name.lower(), _text(value)))
    return tuple(kept)


def _text(value: str) -> str:
    """PostgreSQL text and JSONB cannot hold NUL."""
    return value.replace("\x00", "\ufffd")
