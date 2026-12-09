"""Captured webhook events (docs/database.md, ADR-017, ADR-020)."""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.tenancy import TenantOwned

METHOD_MAX_LENGTH = 16
STATUS_MAX_LENGTH = 16


class EventStatus(StrEnum):
    """Delivery state. Later tasks (T030+) add the delivery states."""

    PENDING = "pending"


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
        CheckConstraint("jsonb_typeof(headers) = 'array'", name="headers_array"),
        Index("ix_webhook_events_user_id_received_at", "user_id", "received_at"),
        Index("ix_webhook_events_endpoint_id_received_at", "endpoint_id", "received_at"),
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
    status: Mapped[str] = mapped_column(String(STATUS_MAX_LENGTH))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
