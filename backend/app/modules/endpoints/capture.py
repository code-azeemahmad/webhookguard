"""Capture tokens: generation, URL building, and the ingestion lookup (ADR-018)."""

import re
import uuid
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.tenancy import TenantContext
from app.modules.auth.models import User
from app.modules.auth.tokens import generate_token, hash_token
from app.modules.endpoints.models import DedupeStrategy, WebhookEndpoint

CAPTURE_TOKEN_PREFIX = "wgc_"  # noqa: S105 - public format marker, not a secret
CAPTURE_TOKEN_BYTES = 32  # 256 bits -> 43 base64url characters
DISPLAY_PREFIX_LENGTH = 12
CAPTURE_PATH_PREFIX = "/webhooks/in/"
_CAPTURE_TOKEN_FORMAT = re.compile(r"wgc_[A-Za-z0-9_-]{43}")


# First key of the advisory lock per capture URL; the second is taken from the token's hash.
CAPTURE_QUEUE_CLASS = 7_047


@dataclass(frozen=True)
class IssuedCaptureToken:
    plaintext: str
    display_prefix: str
    token_hash: bytes


def generate_capture_token() -> IssuedCaptureToken:
    plaintext = CAPTURE_TOKEN_PREFIX + generate_token(CAPTURE_TOKEN_BYTES)
    return IssuedCaptureToken(
        plaintext=plaintext,
        display_prefix=plaintext[:DISPLAY_PREFIX_LENGTH],
        token_hash=hash_token(plaintext),
    )


def looks_like_capture_token(token: str) -> bool:
    return _CAPTURE_TOKEN_FORMAT.fullmatch(token) is not None


def build_capture_url(public_origin: str, token: str) -> str:
    """From configuration only, never the request Host (ADR-013)."""
    return f"{public_origin}{CAPTURE_PATH_PREFIX}{token}"


def queue_keys(token_hash: bytes) -> tuple[int, int]:
    """Captures wait in this queue (shared) before they lock their endpoint, and so do changes
    of the endpoint (exclusive). Row locks alone are not enough: captures share them, so new
    ones would overtake a waiting change for as long as a flood lasts. The row lock still
    decides what is correct; this one only makes it fair (ADR-056)."""
    return CAPTURE_QUEUE_CLASS, int.from_bytes(token_hash[:4], signed=True)


@dataclass(frozen=True)
class CaptureTarget:
    """An endpoint that may receive a capture, and the tenant it belongs to."""

    endpoint_id: uuid.UUID
    tenant: TenantContext
    paused: bool
    dedupe_strategy: DedupeStrategy
    dedupe_header: str | None


class CaptureTokenLookup:
    """Unscoped by design (ADR-017, category 2): ingestion finds the tenant from the token.

    Returns non-deleted endpoints of active owners, paused or not; ingestion decides on paused.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def lock_for_capture(self, token: str) -> CaptureTarget | None:
        """Resolve and lock the endpoint for the rest of the ingestion transaction.

        FOR SHARE conflicts with the FOR NO KEY UPDATE that rotation, deletion and pause
        hold, so a change that commits first wins: PostgreSQL re-checks the token hash and
        ``deleted_at`` after waiting (ADR-018). Endpoints of deactivated owners resolve to
        nothing, like unknown tokens (ADR-020).
        """
        if not looks_like_capture_token(token):
            return None
        token_hash = hash_token(token)
        await self._session.execute(
            select(func.pg_advisory_xact_lock_shared(*queue_keys(token_hash)))
        )
        result = await self._session.execute(
            select(
                WebhookEndpoint.id,
                WebhookEndpoint.user_id,
                WebhookEndpoint.paused_at,
                WebhookEndpoint.dedupe_strategy,
                WebhookEndpoint.dedupe_header,
            )
            .join(User, User.id == WebhookEndpoint.user_id)
            .where(
                WebhookEndpoint.capture_token_hash == token_hash,
                WebhookEndpoint.deleted_at.is_(None),
                User.is_active.is_(True),
            )
            .with_for_update(read=True, of=WebhookEndpoint)
        )
        row = result.first()
        if row is None:
            return None
        # Category 2 of ADR-017: the token, not a principal, identifies the tenant.
        return CaptureTarget(
            endpoint_id=row.id,
            tenant=TenantContext(tenant_id=row.user_id),
            paused=row.paused_at is not None,
            dedupe_strategy=DedupeStrategy(row.dedupe_strategy),
            dedupe_header=row.dedupe_header,
        )
