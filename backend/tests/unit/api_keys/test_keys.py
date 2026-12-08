import hashlib

import pytest

from app.modules.api_keys.keys import (
    API_KEY_PREFIX,
    DISPLAY_PREFIX_LENGTH,
    generate_api_key,
    looks_like_api_key,
    parse_bearer,
)


def test_generated_key_has_prefix_and_256_bits_of_entropy() -> None:
    issued = generate_api_key()

    assert issued.plaintext.startswith(API_KEY_PREFIX)
    # token_urlsafe(32) -> 43 base64url characters
    assert len(issued.plaintext) == len(API_KEY_PREFIX) + 43
    assert issued.display_prefix == issued.plaintext[:DISPLAY_PREFIX_LENGTH]
    assert issued.key_hash == hashlib.sha256(issued.plaintext.encode()).digest()


def test_generated_keys_are_unique() -> None:
    assert generate_api_key().plaintext != generate_api_key().plaintext


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("Bearer wgk_abc", "wgk_abc"),
        ("bearer wgk_abc", "wgk_abc"),
        ("BEARER wgk_abc", "wgk_abc"),
        ("Bearer   wgk_abc  ", "wgk_abc"),  # RFC 6750: 1*SP; surrounding OWS stripped
    ],
)
def test_parse_bearer_accepts_bearer_scheme(header: str, expected: str) -> None:
    assert parse_bearer(header) == expected


@pytest.mark.parametrize(
    "header",
    [
        "",
        "Bearer",
        "Bearer ",
        "Basic dXNlcjpwYXNz",
        "Token wgk_abc",
        "Bearer a b",
        "wgk_abc",
        "Bearer\twgk_abc",
        "Bearer\xa0wgk_abc",
    ],
)
def test_parse_bearer_rejects_other_values(header: str) -> None:
    assert parse_bearer(header) is None


def test_only_exact_key_format_looks_like_a_key() -> None:
    assert looks_like_api_key(generate_api_key().plaintext)
    assert looks_like_api_key("wgk_" + "A" * 43)
    for bad in ["wgk_" + "A" * 42, "wgk_" + "A" * 44, "wgk_" + "A" * 42 + "!", "xyz_" + "A" * 43]:
        assert not looks_like_api_key(bad)
