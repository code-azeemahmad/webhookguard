"""Signing secrets: how they are made, shown and encrypted (ADR-034)."""

import base64
import secrets
import uuid

SECRET_BYTES = 32
SECRET_PREFIX = "whsec_"  # noqa: S105 - public prefix from the Standard Webhooks format


def generate_secret() -> bytes:
    return secrets.token_bytes(SECRET_BYTES)


def display_secret(secret: bytes) -> str:
    """The form receivers configure. The HMAC key is the decoded part after the prefix."""
    return SECRET_PREFIX + base64.b64encode(secret).decode()


def encryption_context(user_id: uuid.UUID, endpoint_id: uuid.UUID, secret_id: uuid.UUID) -> bytes:
    """Ties a stored secret to its owner, endpoint and row. Changing this makes every stored
    secret unreadable."""
    return f"endpoint_signing_secret|{user_id}|{endpoint_id}|{secret_id}".encode()
