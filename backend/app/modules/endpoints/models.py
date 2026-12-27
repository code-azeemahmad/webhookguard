"""Webhook endpoint table (docs/database.md, ADR-017, ADR-018)."""

from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from app.common.text import DISPLAY_NAME_MAX_LENGTH
from app.db.base import Base
from app.db.tenancy import TenantOwned
from app.modules.auth.models import TOKEN_HASH_BYTES
from app.modules.endpoints.destinations import MAX_DESTINATION_URL_LENGTH

MIN_ATTEMPTS, MAX_ATTEMPTS = 1, 20
MIN_TIMEOUT_SECONDS, MAX_TIMEOUT_SECONDS = 1, 30
TOKEN_PREFIX_MAX_LENGTH = 16
DEDUPE_HEADER_MAX_LENGTH = 64
DEDUPE_STRATEGY_MAX_LENGTH = 16
HIDDEN_FIELD_MAX_LENGTH = 100
MAX_HIDDEN_FIELDS = 50


class DedupeStrategy(StrEnum):
    """Where an endpoint's dedupe key comes from (ADR-022). Values are stored."""

    NONE = "none"
    STRIPE = "stripe"  # top-level JSON "id" of the body
    GITHUB = "github"  # X-GitHub-Delivery
    SHOPIFY = "shopify"  # X-Shopify-Webhook-Id
    HEADER = "header"  # a request header named by dedupe_header


def _sql_values(values: type[StrEnum]) -> str:
    return ", ".join(f"'{member.value}'" for member in values)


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
        # Alembic does not compare CHECK text: a test pins the database to DedupeStrategy.
        CheckConstraint(
            f"dedupe_strategy IN ({_sql_values(DedupeStrategy)})", name="dedupe_strategy_known"
        ),
        CheckConstraint(
            "(dedupe_strategy = 'header') = (dedupe_header IS NOT NULL)",
            name="dedupe_header_iff_header_strategy",
        ),
        CheckConstraint(
            f"cardinality(hidden_fields) <= {MAX_HIDDEN_FIELDS}", name="hidden_fields_limit"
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
    dedupe_strategy: Mapped[str] = mapped_column(
        String(DEDUPE_STRATEGY_MAX_LENGTH), default=DedupeStrategy.NONE
    )
    # Lowercase header name; set only for the "header" strategy.
    dedupe_header: Mapped[str | None] = mapped_column(
        String(DEDUPE_HEADER_MAX_LENGTH), default=None
    )
    # Names the owner wants hidden when requests are shown (ADR-057).
    hidden_fields: Mapped[list[str]] = mapped_column(
        ARRAY(String(HIDDEN_FIELD_MAX_LENGTH)), default=list, server_default=text("'{}'")
    )
    paused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
