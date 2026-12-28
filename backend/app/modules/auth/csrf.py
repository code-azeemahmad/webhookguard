"""Origin-based CSRF defence for cookie-authenticated requests (ADR-015)."""

from collections.abc import Mapping
from http import HTTPStatus
from urllib.parse import urlsplit

from fastapi import Request

from app.api.dependencies import AppSettings
from app.common.config import normalize_origin
from app.common.errors import AppError

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

__all__ = [
    "SAFE_METHODS",
    "is_same_origin_request",
    "normalize_origin",
    "parse_request_origin",
    "verify_same_origin",
]


def parse_request_origin(raw: str) -> str | None:
    """Normalize an ``Origin`` header; None unless it is a bare serialized http(s) origin."""
    if raw != raw.strip():
        return None
    parts = urlsplit(raw)
    if parts.username or parts.password or parts.path or parts.query or parts.fragment:
        return None
    if "?" in raw or "#" in raw:  # empty query/fragment markers are still not an origin
        return None
    return normalize_origin(raw)


def is_same_origin_request(method: str, headers: Mapping[str, str], allowed_origin: str) -> bool:
    if method.upper() in SAFE_METHODS:
        return True
    origin = headers.get("origin")
    if origin is not None:
        # An Origin header is authoritative when present (including "null" and empty).
        return parse_request_origin(origin) == allowed_origin
    return headers.get("sec-fetch-site") == "same-origin"


def verify_same_origin(request: Request, settings: AppSettings) -> None:
    """FastAPI dependency: reject cross-site state-changing requests."""
    headers: Mapping[str, str] = request.headers
    if settings.browser_origin != settings.public_origin and "origin" not in headers:
        # "same-origin" would mean a page of the API's own host, not the dashboard (ADR-059).
        headers = {}
    if not is_same_origin_request(request.method, headers, settings.browser_origin):
        raise AppError("CSRF_CHECK_FAILED", "Cross-site request rejected.", HTTPStatus.FORBIDDEN)
