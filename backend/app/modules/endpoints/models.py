"""Webhook endpoint table (docs/database.md, ADR-017, ADR-018)."""

from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.common.text import DISPLAY_NAME_MAX_LENGTH
from app.db.base import Base
from app.db.tenancy import TenantOwned
from app.modules.auth.models import TOKEN_HASH_BYTES
from app.modules.endpoints.destinations import MAX_DESTINATION_URL_LENGTH

MIN_ATTEMPTS, MAX_ATTEMPTS = 1, 20
MIN_TIMEOUT_SECONDS, MAX_TIMEOUT_SECONDS = 1, 30
TOKEN_PREFIX_MAX_LENGTH = 16


class WebhookEndpoint(TenantOwned, Base):
    __tablename__ = "webhook_endpoints"
    __table_args__ = (
        # Target for children's composite FKs (event.endpoint_id, event.user_id), ADR-017.
        UniqueConstraint("id", "user_id"),
        CheckConstraint(
            f"octet_length(capture_token_hash) = {TOKEN_HASH_BYTES}", name="token_hash_sha256"
        ),
        CheckConstraint("length(btrim(name)) > 0", name="name_not_empty"),
        CheckConstraint("destination_url LIKE 'https://%'", name="destination_https"),
        CheckConstraint(
            f"max_attempts BETWEEN {MIN_ATTEMPTS} AND {MAX_ATTEMPTS}", name="max_attempts_range"
        ),
        CheckConstraint(
            f"timeout_seconds BETWEEN {MIN_TIMEOUT_SECONDS} AND {MAX_TIMEOUT_SECONDS}",
            name="timeout_range",
        ),
    )

    # id and user_id (tenant owner) come from TenantOwned.
    name: Mapped[str] = mapped_column(String(DISPLAY_NAME_MAX_LENGTH))
    # Capture token: only its SHA-256 digest is stored (FR-04); the prefix is for display.
    capture_token_hash: Mapped[bytes] = mapped_column(LargeBinary(TOKEN_HASH_BYTES), unique=True)
    capture_token_prefix: Mapped[str] = mapped_column(String(TOKEN_PREFIX_MAX_LENGTH))
    # Secret-bearing (may embed tokens in path/query): never log it.
    destination_url: Mapped[str] = mapped_column(String(MAX_DESTINATION_URL_LENGTH))
    max_attempts: Mapped[int] = mapped_column(Integer)
    timeout_seconds: Mapped[int] = mapped_column(Integer)
    paused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
