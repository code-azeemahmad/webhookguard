"""Transactional outbox (architecture.md, ADR-020).

A record is written in the same transaction as its event, so a committed event always has
work to publish. The dispatcher (T025) claims and publishes unpublished records.
"""

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKeyConstraint, Index, Uuid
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
        Index("ix_outbox_event_id", "event_id"),
        # The dispatcher scans only what is still to publish, oldest first.
        Index(
            "ix_outbox_unpublished_created_at",
            "created_at",
            postgresql_where="published_at IS NULL",
        ),
    )

    # id and user_id (tenant owner) come from TenantOwned.
    event_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
