"""Capture tokens: generation, URL building, and the ingestion lookup (ADR-018)."""

import re
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.tokens import generate_token, hash_token
from app.modules.endpoints.models import WebhookEndpoint

CAPTURE_TOKEN_PREFIX = "wgc_"  # noqa: S105 - public format marker, not a secret
CAPTURE_TOKEN_BYTES = 32  # 256 bits -> 43 base64url characters
DISPLAY_PREFIX_LENGTH = 12
CAPTURE_PATH_PREFIX = "/webhooks/in/"
_CAPTURE_TOKEN_FORMAT = re.compile(r"wgc_[A-Za-z0-9_-]{43}")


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


class CaptureTokenLookup:
    """Unscoped by design (ADR-017, category 2): ingestion finds the tenant from the token.

    Returns non-deleted endpoints, paused or not; the ingestion path decides on paused.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def resolve(self, token: str) -> WebhookEndpoint | None:
        if not looks_like_capture_token(token):
            return None
        result = await self._session.execute(
            select(WebhookEndpoint).where(
                WebhookEndpoint.capture_token_hash == hash_token(token),
                WebhookEndpoint.deleted_at.is_(None),
            )
        )
        return result.scalar_one_or_none()
