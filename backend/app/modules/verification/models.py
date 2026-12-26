"""Providers' webhook secrets of endpoints, encrypted (docs/database.md, ADR-036)."""

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    LargeBinary,
    String,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.common.encryption import KEY_ID_MAX_LENGTH, NONCE_BYTES, TAG_BYTES
from app.db.base import Base
from app.db.tenancy import TenantOwned
from app.modules.security.signatures import SignatureOutcome, SignatureProvider
from app.modules.verification.secrets import MAX_SECRET_LENGTH, MIN_SECRET_LENGTH

REJECTIONS = tuple(outcome for outcome in SignatureOutcome if not outcome.accepted)
_OVERHEAD = NONCE_BYTES + TAG_BYTES


def _sql_values(values: type[SignatureProvider] | tuple[SignatureOutcome, ...]) -> str:
    return ", ".join(f"'{member.value}'" for member in values)


class EndpointVerificationSecret(TenantOwned, Base):
    __tablename__ = "endpoint_verification_secrets"
    __table_args__ = (
        ForeignKeyConstraint(
            ["endpoint_id", "user_id"],
            ["webhook_endpoints.id", "webhook_endpoints.user_id"],
            ondelete="CASCADE",
        ),
        # Alembic does not compare CHECK text: a test pins the database to the enums.
        CheckConstraint(f"provider IN ({_sql_values(SignatureProvider)})", name="provider_known"),
        CheckConstraint(
            f"octet_length(ciphertext) BETWEEN {MIN_SECRET_LENGTH + _OVERHEAD}"
            f" AND {MAX_SECRET_LENGTH + _OVERHEAD}",
            name="ciphertext_length",
        ),
        CheckConstraint("expires_at > created_at", name="expires_after_creation"),
        CheckConstraint(
            "(last_rejected_at IS NULL) = (last_rejection_reason IS NULL)",
            name="rejection_has_reason",
        ),
        CheckConstraint(
            f"last_rejection_reason IN ({_sql_values(REJECTIONS)})", name="rejection_reason_known"
        ),
        # At most one current secret per endpoint; a replaced one has an end.
        Index(
            "uq_endpoint_verification_secrets_current",
            "endpoint_id",
            unique=True,
            postgresql_where=text("expires_at IS NULL"),
        ),
        Index("ix_endpoint_verification_secrets_endpoint_id", "endpoint_id"),
    )

    # id and user_id (tenant owner) come from TenantOwned.
    endpoint_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    provider: Mapped[str] = mapped_column(String(16))
    key_id: Mapped[str] = mapped_column(String(KEY_ID_MAX_LENGTH))  # in ENCRYPTION_KEYS
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # NULL: the current secret. Otherwise it was replaced and is accepted until then.
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    # For the owner, on the current secret. Here and not on the endpoint: captures lock that.
    last_rejected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    last_rejection_reason: Mapped[str | None] = mapped_column(String(16), default=None)
