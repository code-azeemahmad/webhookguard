import hashlib

from app.modules.auth.tokens import SESSION_TOKEN_BYTES, generate_token, hash_token


def test_tokens_are_high_entropy_and_unique() -> None:
    tokens = {generate_token() for _ in range(100)}

    assert len(tokens) == 100
    # token_urlsafe(32) -> 43 base64url characters (256 bits).
    assert all(len(t) >= 43 for t in tokens)
    assert SESSION_TOKEN_BYTES == 32


def test_hash_token_is_sha256_digest() -> None:
    token = generate_token()

    digest = hash_token(token)

    assert digest == hashlib.sha256(token.encode()).digest()
    assert len(digest) == 32
