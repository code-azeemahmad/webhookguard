"""Captured webhook events (docs/database.md, ADR-017, ADR-020)."""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ColumnElement,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    bindparam,
    false,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.tenancy import TenantOwned

METHOD_MAX_LENGTH = 16
STATUS_MAX_LENGTH = 16
DEDUPE_OUTCOME_MAX_LENGTH = 16
DEDUPE_KEY_MAX_LENGTH = 512
LAST_ERROR_MAX_LENGTH = 32


class DedupeOutcome(StrEnum):
    """Why an event was or was not deduplicable (ADR-022)."""

    DISABLED = "disabled"  # the endpoint does not deduplicate
    KEYED = "keyed"
    MISSING = "missing"  # configured, but the request had no usable key: stored as new


class EventStatus(StrEnum):
    """Delivery state of the current generation. Transitions: states.py (ADR-025)."""

    PENDING = "pending"
    PROCESSING = "processing"  # claimed by a worker until lease_expires_at
    RETRY_SCHEDULED = "retry_scheduled"  # due at next_attempt_at
    DELIVERED = "delivered"
    DEAD = "dead"  # given up: every attempt used up, or a permanent failure (ADR-030)
    CANCELLED = "cancelled"  # its endpoint was deleted before delivery


def _sql_values(values: type[StrEnum]) -> str:
    return ", ".join(f"'{member.value}'" for member in values)


class WebhookEvent(TenantOwned, Base):
    __tablename__ = "webhook_events"
    __table_args__ = (
        # Target for children's composite FKs (outbox, attempts), ADR-017.
        UniqueConstraint("id", "user_id"),
        ForeignKeyConstraint(
            ["endpoint_id", "user_id"],
            ["webhook_endpoints.id", "webhook_endpoints.user_id"],
            ondelete="CASCADE",
        ),
        # Alembic does not compare CHECK text: a test pins the database to EventStatus.
        CheckConstraint(f"status IN ({_sql_values(EventStatus)})", name="status_known"),
        CheckConstraint("current_generation >= 1", name="generation_positive"),
        CheckConstraint("attempt_count >= 0", name="attempt_count_non_negative"),
        CheckConstraint(
            "(status = 'processing') = (claim_token IS NOT NULL)"
            " AND (status = 'processing') = (lease_expires_at IS NOT NULL)",
            name="claim_iff_processing",
        ),
        CheckConstraint(
            "(status = 'retry_scheduled') = (next_attempt_at IS NOT NULL)",
            name="next_attempt_iff_scheduled",
        ),
        CheckConstraint(
            "(status = 'delivered') = (delivered_at IS NOT NULL)",
            name="delivered_at_iff_delivered",
        ),
        CheckConstraint("jsonb_typeof(headers) = 'array'", name="headers_array"),
        CheckConstraint(
            f"dedupe_outcome IN ({_sql_values(DedupeOutcome)})", name="dedupe_outcome_known"
        ),
        CheckConstraint(
            "(dedupe_outcome = 'keyed') = (dedupe_key IS NOT NULL)", name="dedupe_key_iff_keyed"
        ),
        CheckConstraint(f"length(dedupe_key) <= {DEDUPE_KEY_MAX_LENGTH}", name="dedupe_key_length"),
        # A key is remembered for as long as its event exists (ADR-022).
        Index(
            "uq_webhook_events_endpoint_id_dedupe_key",
            "endpoint_id",
            "dedupe_key",
            unique=True,
            postgresql_where="dedupe_key IS NOT NULL",
        ),
        # Holds all that the figures are counted from, so that the webhooks are not read (ADR-053).
        Index(
            "ix_webhook_events_figures",
            "user_id",
            "received_at",
            postgresql_include=[
                "endpoint_id",
                "status",
                "delivered_at",
                "current_generation",
                "attempt_count",
            ],
        ),
        Index("ix_webhook_events_endpoint_id_received_at", "endpoint_id", "received_at"),
        # The oldest of all tenants, for deleting them (ADR-050).
        Index("ix_webhook_events_received_at", "received_at"),
        # Listing by a status that few events have (ADR-032).
        Index("ix_webhook_events_user_id_status_received_at", "user_id", "status", "received_at"),
        # Undelivered events only, for the sweeper (ADR-027).
        Index("ix_webhook_events_pending", "endpoint_id", postgresql_where="status = 'pending'"),
        Index(
            "ix_webhook_events_next_attempt_at",
            "next_attempt_at",
            postgresql_where="status = 'retry_scheduled'",
        ),
        Index(
            "ix_webhook_events_lease_expires_at",
            "lease_expires_at",
            postgresql_where="status = 'processing'",
        ),
        # Counted by the monitor (ADR-042).
        Index("ix_webhook_events_dead", "id", postgresql_where="status = 'dead'"),
    )

    # id and user_id (tenant owner) come from TenantOwned.
    endpoint_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    method: Mapped[str] = mapped_column(String(METHOD_MAX_LENGTH))
    # Raw, still percent-encoded. The request path is not stored: it holds the capture token.
    query_string: Mapped[str] = mapped_column(Text)
    # [[name, value], ...] in received order, duplicates kept, filtered per ADR-020.
    headers: Mapped[list[Any]] = mapped_column(JSONB)
    # Exact bytes as received (FR-07); never parsed and re-serialised.
    body: Mapped[bytes] = mapped_column(LargeBinary)
    content_type: Mapped[str | None] = mapped_column(Text, default=None)
    # Namespaced by source, e.g. "github:<delivery id>"; NULL unless dedupe_outcome = keyed.
    dedupe_key: Mapped[str | None] = mapped_column(Text, default=None)
    dedupe_outcome: Mapped[str] = mapped_column(String(DEDUPE_OUTCOME_MAX_LENGTH))
    # The provider's signature was checked at capture (ADR-036). False: the endpoint did not check.
    signature_verified: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    status: Mapped[str] = mapped_column(String(STATUS_MAX_LENGTH))
    # A replay (ADR-031) starts a new generation; attempts are counted per generation.
    current_generation: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"))
    # Attempts claimed so far, including ones whose worker crashed (ADR-025).
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    # The delivery claim currently holding the event, and when it may be taken over.
    claim_token: Mapped[uuid.UUID | None] = mapped_column(Uuid, default=None)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    # Why the latest attempt failed, e.g. "http_503" or "timeout" (ADR-028). Never details.
    last_error: Mapped[str | None] = mapped_column(String(LAST_ERROR_MAX_LENGTH), default=None)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


def has_status(status: EventStatus) -> ColumnElement[bool]:
    """``status`` as a constant in the SQL text, not a parameter: PostgreSQL uses a partial
    index only if the query visibly repeats its condition."""
    return WebhookEvent.status == bindparam(None, status.value, literal_execute=True)
