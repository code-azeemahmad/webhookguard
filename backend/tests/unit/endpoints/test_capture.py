import hashlib

from app.modules.endpoints.capture import (
    CAPTURE_PATH_PREFIX,
    CAPTURE_TOKEN_PREFIX,
    DISPLAY_PREFIX_LENGTH,
    build_capture_url,
    generate_capture_token,
    looks_like_capture_token,
)


def test_capture_token_format_and_digest() -> None:
    issued = generate_capture_token()

    assert issued.plaintext.startswith(CAPTURE_TOKEN_PREFIX)
    assert len(issued.plaintext) == len(CAPTURE_TOKEN_PREFIX) + 43
    assert issued.display_prefix == issued.plaintext[:DISPLAY_PREFIX_LENGTH]
    assert issued.token_hash == hashlib.sha256(issued.plaintext.encode()).digest()
    assert looks_like_capture_token(issued.plaintext)


def test_capture_tokens_are_unique() -> None:
    assert generate_capture_token().plaintext != generate_capture_token().plaintext


def test_only_exact_format_looks_like_a_capture_token() -> None:
    for bad in ["wgc_" + "A" * 42, "wgk_" + "A" * 43, "wgc_" + "A" * 42 + "/", ""]:
        assert not looks_like_capture_token(bad)


def test_capture_url_is_built_from_configured_origin() -> None:
    url = build_capture_url("https://wg.example.com", "wgc_abc")

    assert url == f"https://wg.example.com{CAPTURE_PATH_PREFIX}wgc_abc"
    assert CAPTURE_PATH_PREFIX == "/webhooks/in/"
