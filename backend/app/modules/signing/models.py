"""Signing secrets of endpoints, encrypted (docs/database.md, ADR-034)."""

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
from app.modules.signing.secrets import SECRET_BYTES


class EndpointSigningSecret(TenantOwned, Base):
    __tablename__ = "endpoint_signing_secrets"
    __table_args__ = (
        ForeignKeyConstraint(
            ["endpoint_id", "user_id"],
            ["webhook_endpoints.id", "webhook_endpoints.user_id"],
            ondelete="CASCADE",
        ),
        CheckConstraint(
            f"octet_length(ciphertext) = {NONCE_BYTES + SECRET_BYTES + TAG_BYTES}",
            name="ciphertext_length",
        ),
        CheckConstraint("expires_at > created_at", name="expires_after_creation"),
        # At most one current secret per endpoint; a replaced one has an end.
        Index(
            "uq_endpoint_signing_secrets_current",
            "endpoint_id",
            unique=True,
            postgresql_where=text("expires_at IS NULL"),
        ),
        Index("ix_endpoint_signing_secrets_endpoint_id", "endpoint_id"),
    )

    # id and user_id (tenant owner) come from TenantOwned.
    endpoint_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    key_id: Mapped[str] = mapped_column(String(KEY_ID_MAX_LENGTH))  # in ENCRYPTION_KEYS
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # NULL: the current secret. Otherwise it was replaced and signs until then.
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
