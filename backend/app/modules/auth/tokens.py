"""Opaque bearer tokens: high-entropy random values stored only as SHA-256 digests."""

import hashlib
import secrets

SESSION_TOKEN_BYTES = 32  # 256 bits


def generate_token() -> str:
    return secrets.token_urlsafe(SESSION_TOKEN_BYTES)


def hash_token(token: str) -> bytes:
    # A fast hash is appropriate: tokens are 256-bit random, so brute force is infeasible.
    return hashlib.sha256(token.encode()).digest()
