"""API key table (docs/database.md, ADR-016)."""

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Index, LargeBinary, String
from sqlalchemy.orm import Mapped, mapped_column

from app.common.text import DISPLAY_NAME_MAX_LENGTH
from app.db.base import Base
from app.db.tenancy import TenantOwned
from app.modules.auth.models import TOKEN_HASH_BYTES

KEY_PREFIX_MAX_LENGTH = 16


class ApiKey(TenantOwned, Base):
    __tablename__ = "api_keys"
    __table_args__ = (
        CheckConstraint(f"octet_length(key_hash) = {TOKEN_HASH_BYTES}", name="key_hash_sha256"),
        CheckConstraint(
            "expires_at IS NULL OR expires_at > created_at", name="expires_after_created"
        ),
        CheckConstraint("length(name) > 0", name="name_not_empty"),
        # To delete old ones (ADR-051).
        Index("ix_api_keys_revoked_at", "revoked_at", postgresql_where="revoked_at IS NOT NULL"),
    )

    # id and user_id (tenant owner) come from TenantOwned.
    name: Mapped[str] = mapped_column(String(DISPLAY_NAME_MAX_LENGTH))
    # Non-secret display prefix ("wgk_" + 8 chars) so users can tell keys apart.
    key_prefix: Mapped[str] = mapped_column(String(KEY_PREFIX_MAX_LENGTH))
    key_hash: Mapped[bytes] = mapped_column(LargeBinary(TOKEN_HASH_BYTES), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
