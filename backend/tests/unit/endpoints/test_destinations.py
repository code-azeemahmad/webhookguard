import pytest

from app.modules.endpoints.destinations import (
    MAX_DESTINATION_URL_LENGTH,
    InvalidDestinationError,
    validate_destination_url,
)


@pytest.mark.parametrize(
    ("url", "stored"),
    [
        ("https://example.com/hook", "https://example.com/hook"),
        (
            "https://api.example.com:8443/webhooks?source=wg",
            "https://api.example.com:8443/webhooks?source=wg",
        ),
        ("https://example.com:443/hook", "https://example.com:443/hook"),
        ("https://EXAMPLE.com/Path", "https://example.com/Path"),
        ("HTTPS://example.com/h", "https://example.com/h"),
        ("https://example.com./h", "https://example.com/h"),
        ("https://8.8.8.8/hook", "https://8.8.8.8/hook"),
        ("https://[2606:4700:4700::1111]/hook", "https://[2606:4700:4700::1111]/hook"),
        ("https://xn--bcher-kva.example/hook", "https://xn--bcher-kva.example/hook"),
        ("https://example.com/a%20b?q=%C3%A9", "https://example.com/a%20b?q=%C3%A9"),
        ("https://example.com", "https://example.com"),
    ],
)
def test_accepts_public_https_urls_and_normalises_them(url: str, stored: str) -> None:
    assert validate_destination_url(f"  {url}  ") == stored


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("http://example.com/hook", "https"),
        ("ftp://example.com/hook", "https"),
        ("example.com/hook", "https"),
        ("https://", "host"),
        ("https:///path", "host"),
        ("https://example.com/hook#frag", "fragment"),
        ("https://user:pass@example.com/hook", "credentials"),
        ("https://token@example.com/hook", "credentials"),
        ("https://example.com:0/hook", "port"),
        ("https://example.com:99999/hook", "port"),
        # Only 443 and 8443 (ADR-026).
        ("https://example.com:22/hook", "port"),
        ("https://example.com:80/hook", "port"),
        ("https://example.com:4443/hook", "port"),
        ("https://8.8.8.8:5432/hook", "port"),
        ("https://127.0.0.1/hook", "public"),
        ("https://10.1.2.3/hook", "public"),
        ("https://172.16.0.1/hook", "public"),
        ("https://192.168.1.1/hook", "public"),
        ("https://169.254.169.254/latest/meta-data", "public"),
        ("https://100.64.0.1/hook", "public"),
        ("https://0.0.0.0/hook", "public"),
        ("https://[::1]/hook", "public"),
        ("https://[fe80::1]/hook", "public"),
        ("https://[fd00::1]/hook", "public"),
        ("https://[::ffff:127.0.0.1]/hook", "public"),
        ("https://localhost/hook", "local"),
        ("https://LOCALHOST./hook", "local"),
        ("https://api.localhost/hook", "local"),
        ("https://postgres/hook", "local"),
        ("https://redis:8443/hook", "local"),
        ("https://exa mple.com/hook", "spaces"),
        # Non-canonical IPv4 spellings that resolvers treat as addresses (WHATWG, inet_aton).
        ("https://127.1/hook", "public"),
        ("https://10.1/hook", "public"),
        ("https://0x7f.0.0.1/hook", "public"),
        ("https://0177.0.0.1/hook", "public"),
        ("https://1.2.3.0x10/hook", "public"),
        ("https://127.0.0.1./hook", "public"),
        ("https://169.254.169.254./latest", "public"),
        ("https://2130706433/hook", "local"),
        # IPv4 embedded in IPv6, multicast, zone ids.
        ("https://[64:ff9b::a00:1]/hook", "public"),
        ("https://[64:ff9b:1::a00:1]/hook", "public"),
        ("https://[2002:7f00:1::]/hook", "public"),
        ("https://[::7f00:1]/hook", "public"),
        ("https://[2001:0:4136:e378:8000:63bf:f5ff:fffe]/hook", "public"),
        ("https://[2606:4700::1%25eth0]/hook", "public"),
        ("https://224.0.0.1/hook", "public"),
        ("https://[ff0e::1]/hook", "public"),
        # Characters one parser drops and another keeps; non-ASCII; backslash.
        ("https://exa\tmple.com/hook", "control"),
        ("https://127.0.0.1\n.example.com/", "control"),
        ("https://example.com/\x00", "control"),
        ("\x01https://example.com/", "control"),
        ("https://example.com/\x7f", "control"),
        ("https://bücher.example/hook", "non-ascii"),
        ("https://example.com\\@evil.example/", "credentials"),
        ("https://[::1/hook", "host"),
        ("https://exa_mple.com/hook", "host"),
        ("https://-bad.example.com/hook", "host"),
        ("https://a..example.com/hook", "host"),
    ],
)
def test_rejects_unsafe_or_invalid_urls(url: str, reason: str) -> None:
    with pytest.raises(InvalidDestinationError) as excinfo:
        validate_destination_url(url)

    message = str(excinfo.value)
    assert reason in message.lower()
    assert url not in message  # never echo the (secret-bearing) URL


def test_rejects_overlong_urls() -> None:
    url = "https://example.com/" + "a" * MAX_DESTINATION_URL_LENGTH

    with pytest.raises(InvalidDestinationError):
        validate_destination_url(url)
