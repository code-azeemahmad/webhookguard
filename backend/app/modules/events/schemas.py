"""Event API contracts (ADR-031, ADR-032)."""

import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Annotated, Any, Self

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field

from app.modules.delivery.models import AttemptStatus, DeliveryAttempt
from app.modules.events.models import EventStatus
from app.modules.events.payloads import BodyOut, body_out, visible_headers
from app.modules.ingestion.request_capture import first_header
from app.modules.security.redaction import plain_name, redact_body, redact_query


def _chosen(hidden_fields: Iterable[str]) -> frozenset[str]:
    return frozenset(plain_name(name) for name in hidden_fields)


DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 100


def _utc(value: datetime) -> datetime:
    try:
        return value.astimezone(UTC)
    except OverflowError:
        raise ValueError("date out of range") from None


Timestamp = Annotated[AwareDatetime, AfterValidator(_utc)]


class PageQuery(BaseModel):
    # A mistyped filter must not silently return everything.
    model_config = ConfigDict(extra="forbid")

    cursor: str | None = None
    limit: int = Field(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE)


class EventListQuery(PageQuery):
    status: EventStatus | None = None
    endpoint_id: uuid.UUID | None = None
    received_from: Timestamp | None = None  # included
    received_to: Timestamp | None = None  # not included


class ReplayOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    status: EventStatus
    generation: int


class EventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    endpoint_id: uuid.UUID
    status: EventStatus
    generation: int
    attempt_count: int
    next_attempt_at: datetime | None
    last_error: str | None
    signature_verified: bool  # False: the endpoint did not check signatures
    received_at: datetime
    delivered_at: datetime | None


class CapturedRequestOut(BaseModel):
    query_string: str
    headers: list[tuple[str, str]]
    body: BodyOut


class EventDetailOut(EventOut):
    method: str
    content_type: str | None
    request: CapturedRequestOut | None = None  # None: not shown to API keys

    @classmethod
    def of(cls, row: Any, *, with_payload: bool) -> Self:
        event = cls.model_validate(row)
        if not with_payload:
            return event
        chosen = _chosen(row.hidden_fields)
        request = CapturedRequestOut(
            query_string=redact_query(row.query_string, chosen),
            headers=visible_headers(row.headers, chosen),
            body=body_out(row.body_preview, row.body_size, row.content_type, chosen),
        )
        return event.model_copy(update={"request": request})


class AttemptResponseOut(BaseModel):
    """The destination's answer; empty if there was none."""

    headers: list[tuple[str, str]]
    body_excerpt: str | None


class AttemptOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    generation: int
    attempt_number: int
    status: AttemptStatus
    http_status_code: int | None
    duration_ms: int | None
    error_type: str | None
    started_at: datetime
    completed_at: datetime | None
    response: AttemptResponseOut | None = None  # None: not shown to API keys

    @classmethod
    def of(
        cls, attempt: DeliveryAttempt, hidden_fields: Iterable[str], *, with_payload: bool
    ) -> Self:
        out = cls.model_validate(attempt)
        if not with_payload:
            return out
        headers = tuple((name, value) for name, value in attempt.response_headers or [])
        excerpt = attempt.response_body_excerpt
        chosen = _chosen(hidden_fields)
        response = AttemptResponseOut(
            headers=visible_headers(headers, chosen),
            # A destination may echo what it was sent, secrets included.
            body_excerpt=excerpt
            and redact_body(excerpt, first_header(headers, "content-type"), chosen),
        )
        return out.model_copy(update={"response": response})
