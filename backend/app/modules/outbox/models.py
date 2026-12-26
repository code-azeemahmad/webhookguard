"""Transactional outbox (architecture.md, ADR-020).

A record is written in the same transaction as its event, so a committed event always has
work to publish. The dispatcher (T025, ADR-024) claims and publishes unpublished records.
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.tenancy import TenantOwned


class OutboxRecord(TenantOwned, Base):
    __tablename__ = "outbox"
    __table_args__ = (
        ForeignKeyConstraint(
            ["event_id", "user_id"],
            ["webhook_events.id", "webhook_events.user_id"],
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "published_at IS NULL OR published_at >= created_at", name="published_after_created"
        ),
        CheckConstraint("publish_attempts >= 0", name="publish_attempts_non_negative"),
        # A published record holds no claim (ADR-024).
        CheckConstraint(
            "published_at IS NULL OR claim_token IS NULL", name="published_not_claimed"
        ),
        Index("ix_outbox_event_id", "event_id"),
        # Whether any record is due.
        Index(
            "ix_outbox_unpublished_available_at",
            "available_at",
            "id",
            postgresql_where="published_at IS NULL",
        ),
        # Per tenant: its waiting records, and those sent recently (ADR-029).
        Index(
            "ix_outbox_waiting_by_tenant",
            "user_id",
            "available_at",
            "id",
            postgresql_where="published_at IS NULL",
        ),
        Index(
            "ix_outbox_published_by_tenant",
            "user_id",
            "published_at",
            postgresql_where="published_at IS NOT NULL",
        ),
    )

    # id and user_id (tenant owner) come from TenantOwned.
    event_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("statement_timestamp()")
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    # When the record may next be claimed: creation, then claim time + lease, or failure
    # time + backoff (ADR-024). Always from the database clock, which claims compare it to.
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("statement_timestamp()")
    )
    # The dispatcher claim currently holding the record, if any.
    claim_token: Mapped[uuid.UUID | None] = mapped_column(Uuid, default=None)
    publish_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    # Exception class name of the last failed publish (never its message).
    last_publish_error: Mapped[str | None] = mapped_column(String(100), default=None)
