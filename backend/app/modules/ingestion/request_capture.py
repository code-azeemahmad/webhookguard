"""Bounded raw request capture for public ingestion (FR-06, FR-07, ADR-020).

Pure functions over the ASGI request parts, so limits and header policy are unit-testable.
Body bytes are kept exactly as received; nothing is parsed or re-serialised.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime
from http import HTTPStatus

from app.common.errors import AppError

MAX_QUERY_STRING_BYTES = 8192

# Credentials: never stored (ADR-020); signatures use provider headers, not these.
CREDENTIAL_HEADERS = frozenset({"authorization", "proxy-authorization", "cookie"})
# Hop-by-hop (RFC 9110 §7.6.1) and message framing, which describe this connection only.
HOP_BY_HOP_HEADERS = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-connection",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
        "content-length",
        "expect",
    }
)
# Set or overwritten by our proxy (ADR-013): not what the provider sent. Nginx also drops
# the client's Connection header, so headers it nominates are only removed on direct access.
PROXY_HEADERS = frozenset({"host", "forwarded", "x-real-ip"})
PROXY_HEADER_PREFIXES = ("x-forwarded-", "x-wg-")
EXCLUDED_HEADERS = CREDENTIAL_HEADERS | HOP_BY_HOP_HEADERS | PROXY_HEADERS

# request-target query characters (RFC 3986 query, already percent-encoded): visible ASCII
# except '#'. Anything else means the client or a proxy sent a malformed request line.
_QUERY_BYTES = frozenset(range(0x21, 0x7F)) - {ord("#")}

Headers = tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class CaptureLimits:
    max_body_bytes: int
    max_header_count: int
    max_header_bytes: int


@dataclass(frozen=True)
class CapturedRequest:
    method: str
    query_string: str
    headers: Headers
    content_type: str | None
    body: bytes
    received_at: datetime

    @property
    def stored_size(self) -> int:
        """In bytes. Headers and the query string count too: they take up the same disk."""
        headers = sum(len(name) + len(value) for name, value in self.headers)
        return len(self.body) + len(self.query_string) + headers


def _headers_too_large() -> AppError:
    return AppError(
        "HEADERS_TOO_LARGE",
        "Request headers are too large.",
        HTTPStatus.REQUEST_HEADER_FIELDS_TOO_LARGE,
    )


def _connection_tokens(raw: list[tuple[bytes, bytes]]) -> set[str]:
    tokens: set[str] = set()
    for name, value in raw:
        if name.lower() == b"connection":
            tokens.update(t.strip().lower() for t in value.decode("latin-1").split(","))
    return tokens


def header_key(name: str) -> str:
    """For comparing names. CGI-style receivers read ``X_A`` and ``X-A`` as the same header, so
    a filter must treat them alike."""
    return name.lower().replace("_", "-")


def _excluded(name: str, connection_tokens: set[str]) -> bool:
    key = header_key(name)
    return (
        key in EXCLUDED_HEADERS
        or key.startswith(PROXY_HEADER_PREFIXES)
        or name in connection_tokens
    )


def is_stored_header(name: str) -> bool:
    """Whether ingestion keeps a header with this (lowercase) name, ignoring Connection."""
    return not _excluded(name, set())


def select_headers(raw: list[tuple[bytes, bytes]], limits: CaptureLimits) -> Headers:
    """Headers to store, in received order with duplicates kept.

    Limits count every received header (dropped ones included), so they bound the work
    done for the request, not just what is stored.
    """
    # Nginx adds a fixed handful of headers (proxy_headers.conf), included in these counts.
    if len(raw) > limits.max_header_count:
        raise _headers_too_large()
    if sum(len(n) + len(v) for n, v in raw) > limits.max_header_bytes:
        raise _headers_too_large()

    connection_tokens = _connection_tokens(raw)
    kept: list[tuple[str, str]] = []
    for raw_name, raw_value in raw:
        name = raw_name.decode("latin-1").lower()
        if _excluded(name, connection_tokens):
            continue
        if b"\x00" in raw_value:
            raise AppError("INVALID_HEADER", "Request headers are malformed.")
        # latin-1 maps every byte to one code point, so stored values round-trip exactly.
        kept.append((name, raw_value.decode("latin-1")))
    return tuple(kept)


def first_header(headers: Headers, name: str) -> str | None:
    return next((value for key, value in headers if key == name), None)


def validate_query_string(raw: bytes) -> str:
    if len(raw) > MAX_QUERY_STRING_BYTES:
        raise AppError(
            "QUERY_STRING_TOO_LONG", "Query string is too long.", HTTPStatus.REQUEST_URI_TOO_LONG
        )
    if not set(raw) <= _QUERY_BYTES:
        raise AppError("INVALID_QUERY_STRING", "Query string is malformed.")
    return raw.decode("ascii")


def parse_content_length(value: str | None) -> int | None:
    """The server validates framing first; this only refuses to guess at odd values."""
    if value is None:
        return None
    if not (value.isascii() and value.isdigit()):
        raise AppError("INVALID_BODY_LENGTH", "Content-Length is malformed.")
    return int(value)


def _payload_too_large() -> AppError:
    return AppError(
        "PAYLOAD_TOO_LARGE", "Request body is too large.", HTTPStatus.REQUEST_ENTITY_TOO_LARGE
    )


def _invalid_length() -> AppError:
    return AppError("INVALID_BODY_LENGTH", "Request body does not match Content-Length.")


async def read_bounded_body(
    chunks: AsyncIterator[bytes], declared_length: int | None, limits: CaptureLimits
) -> bytes:
    """Read at most ``max_body_bytes``; reject a too-large declared length before reading."""
    if declared_length is not None and declared_length > limits.max_body_bytes:
        raise _payload_too_large()
    body = bytearray()
    async for chunk in chunks:
        body += chunk
        if declared_length is not None and len(body) > declared_length:
            raise _invalid_length()
        if len(body) > limits.max_body_bytes:
            raise _payload_too_large()
    if declared_length is not None and len(body) != declared_length:
        raise _invalid_length()
    return bytes(body)
