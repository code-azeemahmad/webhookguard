"""Providers' webhook secrets: which ones are accepted, and how they are encrypted (ADR-036)."""

import re
import uuid

from app.modules.security.signatures import SignatureProvider

MIN_SECRET_LENGTH = 16
MAX_SECRET_LENGTH = 255
STRIPE_SECRET_PREFIX = "whsec_"  # noqa: S105 - public prefix
# Printable ASCII, so characters are bytes. A space at either end is a copying mistake.
_SECRET_FORMAT = re.compile(r"[!-~]([ -~]*[!-~])?")


def validate_secret(provider: SignatureProvider, secret: str) -> None:
    """Raises ValueError. The message never contains the secret."""
    if not MIN_SECRET_LENGTH <= len(secret) <= MAX_SECRET_LENGTH:
        raise ValueError(f"secret must be {MIN_SECRET_LENGTH}-{MAX_SECRET_LENGTH} characters")
    if not _SECRET_FORMAT.fullmatch(secret):
        raise ValueError("secret must be printable ASCII, without spaces at the start or end")
    if provider is SignatureProvider.STRIPE and not secret.startswith(STRIPE_SECRET_PREFIX):
        raise ValueError(
            f"a Stripe webhook secret starts with {STRIPE_SECRET_PREFIX}; API keys do not work"
        )


def encryption_context(user_id: uuid.UUID, endpoint_id: uuid.UUID, secret_id: uuid.UUID) -> bytes:
    """Ties a stored secret to its owner, endpoint and row. Changing this makes every stored
    secret unreadable."""
    return f"endpoint_verification_secret|{user_id}|{endpoint_id}|{secret_id}".encode()
