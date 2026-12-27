"""Delivery attempt history (docs/database.md, T032, ADR-028)."""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.tenancy import TenantOwned

ATTEMPT_STATUS_MAX_LENGTH = 16
ERROR_TYPE_MAX_LENGTH = 32
# Of the response body, in bytes before decoding, so also a limit on characters.
RESPONSE_EXCERPT_BYTES = 4096


class AttemptStatus(StrEnum):
    STARTED = "started"
    SUCCEEDED = "succeeded"  # the destination answered 2xx
    FAILED = "failed"  # any other answer, or none
    LOST = "lost"  # the worker stopped; the destination may have received the request
    NOT_SENT = "not_sent"  # our fault: refunded, and the next claim reuses the number


class DeliveryAttempt(TenantOwned, Base):
    __tablename__ = "delivery_attempts"
    __table_args__ = (
        UniqueConstraint("event_id", "generation", "attempt_number"),
        ForeignKeyConstraint(
            ["event_id", "user_id"],
            ["webhook_events.id", "webhook_events.user_id"],
            ondelete="CASCADE",
        ),
        # Alembic does not compare CHECK text: a test pins the database to AttemptStatus.
        CheckConstraint(
            f"status IN ({', '.join(repr(s.value) for s in AttemptStatus)})", name="status_known"
        ),
        CheckConstraint("generation >= 1 AND attempt_number >= 1", name="numbers_positive"),
        CheckConstraint(
            "(status = 'started') = (completed_at IS NULL)", name="completed_unless_started"
        ),
        CheckConstraint(
            f"length(response_body_excerpt) <= {RESPONSE_EXCERPT_BYTES}", name="excerpt_length"
        ),
        # Recent attempts of all customers, for the monitor (ADR-042).
        Index(
            "ix_delivery_attempts_completed_at",
            "completed_at",
            postgresql_where="completed_at IS NOT NULL",
        ),
    )

    # id and user_id (tenant owner) come from TenantOwned.
    event_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    generation: Mapped[int] = mapped_column(Integer)
    attempt_number: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(ATTEMPT_STATUS_MAX_LENGTH))
    http_status_code: Mapped[int | None] = mapped_column(Integer, default=None)
    duration_ms: Mapped[int | None] = mapped_column(Integer, default=None)
    # [[name, value], ...] like webhook_events.headers; never cookies or credentials.
    response_headers: Mapped[list[Any] | None] = mapped_column(
        JSONB(none_as_null=True), default=None
    )
    # Untrusted text from the destination: escape it wherever it is shown.
    response_body_excerpt: Mapped[str | None] = mapped_column(Text, default=None)
    error_type: Mapped[str | None] = mapped_column(String(ERROR_TYPE_MAX_LENGTH), default=None)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
