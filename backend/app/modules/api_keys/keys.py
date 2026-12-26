"""API key material: generation, display prefix, digest, and Bearer header parsing."""

import re
from dataclasses import dataclass

from app.modules.auth.tokens import generate_token, hash_token

API_KEY_PREFIX = "wgk_"
API_KEY_BYTES = 32  # 256 bits -> 43 base64url characters
# "wgk_" + 8 random characters: enough to tell keys apart in the UI, reveals 48 of 256 bits.
DISPLAY_PREFIX_LENGTH = 12
_API_KEY_FORMAT = re.compile(r"wgk_[A-Za-z0-9_-]{43}")
BEARER_SCHEME = "bearer"


@dataclass(frozen=True)
class IssuedKey:
    plaintext: str
    display_prefix: str
    key_hash: bytes


def generate_api_key() -> IssuedKey:
    plaintext = API_KEY_PREFIX + generate_token(API_KEY_BYTES)
    return IssuedKey(
        plaintext=plaintext,
        display_prefix=plaintext[:DISPLAY_PREFIX_LENGTH],
        key_hash=hash_token(plaintext),
    )


def parse_bearer(authorization: str) -> str | None:
    """Token from ``Bearer <token>`` (RFC 6750: scheme, 1*SP, token); None otherwise.

    Only ASCII spaces separate; tabs and other whitespace are rejected, not normalized.
    """
    scheme, _, rest = authorization.strip(" ").partition(" ")
    token = rest.lstrip(" ")
    if scheme.lower() != BEARER_SCHEME or not token or any(c.isspace() for c in token):
        return None
    return token


def looks_like_api_key(token: str) -> bool:
    """Exact format check before hashing: bounds work for garbage tokens."""
    return _API_KEY_FORMAT.fullmatch(token) is not None
