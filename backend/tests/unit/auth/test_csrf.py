import pytest
from fastapi import Request

from app.common.config import AppEnv, Settings
from app.common.errors import AppError
from app.modules.auth.csrf import is_same_origin_request, normalize_origin, verify_same_origin

ALLOWED = "https://app.example.com"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://app.example.com", "https://app.example.com"),
        ("HTTPS://App.Example.com", "https://app.example.com"),
        ("https://app.example.com:443", "https://app.example.com"),
        ("http://localhost:80", "http://localhost"),
        ("http://localhost:8080", "http://localhost:8080"),
        ("https://app.example.com/", "https://app.example.com"),
    ],
)
def test_normalize_origin(raw: str, expected: str) -> None:
    assert normalize_origin(raw) == expected


@pytest.mark.parametrize("raw", ["null", "", "app.example.com", "ftp://app.example.com"])
def test_normalize_origin_rejects_non_http_origins(raw: str) -> None:
    assert normalize_origin(raw) is None


@pytest.mark.parametrize("method", ["GET", "HEAD", "OPTIONS"])
def test_safe_methods_always_pass(method: str) -> None:
    assert is_same_origin_request(method, {"origin": "https://evil.example"}, ALLOWED)


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"origin": "https://app.example.com"}, True),
        ({"origin": "https://app.example.com:443"}, True),
        ({"origin": "https://evil.example"}, False),
        ({"origin": "https://app.example.com.evil.example"}, False),
        ({"origin": "http://app.example.com"}, False),
        ({"origin": "null"}, False),
        # Browsers send a serialized origin only; anything else is not a browser Origin.
        ({"origin": "https://app.example.com/"}, False),
        ({"origin": "https://u@app.example.com"}, False),
        ({"origin": "https://app.example.com?x=1"}, False),
        ({"origin": "https://app.example.com?"}, False),
        ({"origin": " https://app.example.com"}, False),
        # Origin wins over Sec-Fetch-Site when both are present.
        ({"origin": "https://evil.example", "sec-fetch-site": "same-origin"}, False),
        ({"sec-fetch-site": "same-origin"}, True),
        ({"sec-fetch-site": "same-site"}, False),
        ({"sec-fetch-site": "cross-site"}, False),
        ({"sec-fetch-site": "none"}, False),
        ({}, False),
    ],
)
@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_unsafe_methods_require_same_origin(
    method: str, headers: dict[str, str], expected: bool
) -> None:
    assert is_same_origin_request(method, headers, ALLOWED) is expected


def _post_from(origin: str) -> Request:
    return _post(b"origin", origin.encode())


def _post(name: bytes, value: bytes) -> Request:
    return Request({"type": "http", "method": "POST", "headers": [(name, value)]})


def test_without_an_origin_a_page_of_the_api_host_is_not_the_dashboard() -> None:
    request = _post(b"sec-fetch-site", b"same-origin")
    one_host = Settings(app_env=AppEnv.TEST, public_base_url="https://app.example.com")
    two_hosts = Settings(
        app_env=AppEnv.TEST,
        public_base_url="https://api.example.com",
        dashboard_origin="https://app.example.com",
    )

    verify_same_origin(request, one_host)
    with pytest.raises(AppError, match="Cross-site"):
        verify_same_origin(request, two_hosts)


def test_only_the_dashboard_may_write_when_it_has_an_origin_of_its_own() -> None:
    settings = Settings(
        app_env=AppEnv.TEST,
        public_base_url="https://api.example.com",
        dashboard_origin="https://app.example.com",
    )

    verify_same_origin(_post_from("https://app.example.com"), settings)
    for other in ("https://api.example.com", "https://evil.example.com"):
        with pytest.raises(AppError, match="Cross-site"):
            verify_same_origin(_post_from(other), settings)
