"""Outbound webhook requests through the egress proxy (T031, ADR-008, ADR-026).

The worker has no route to the internet. Every request is an HTTPS tunnel (CONNECT) through
the egress proxy, which resolves the name, refuses non-public addresses and connects to the
address it checked, so a changing DNS answer cannot redirect a request (rebinding). This
module enforces the rest: HTTPS on allowed ports only, certificate checks, no redirects, one
deadline for the whole exchange, and a bounded response.

Failures carry a kind and nothing else: destination URLs may contain secrets.
"""

import asyncio
import ssl
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import httpx

from app.common.config import WorkerSettings
from app.modules.endpoints.destinations import InvalidDestinationError, validate_destination_url
from app.modules.ingestion.request_capture import HOP_BY_HOP_HEADERS

MAX_RESPONSE_BYTES = 65_536
# Set here for each request. Anything else describing the connection is dropped.
_OWN_HEADERS = HOP_BY_HOP_HEADERS | {"host", "accept-encoding"}
_PROXY_HEADER_PREFIX = "proxy-"


class FailureKind(StrEnum):
    """Why no response was obtained. Values are logged and will be stored (T032)."""

    BLOCKED = "blocked"  # the destination is not allowed (URL, port or resolved address)
    TIMEOUT = "timeout"
    CONNECTION = "connection"  # DNS failure, refused, reset
    TLS = "tls"
    PROTOCOL = "protocol"  # not valid HTTP, in either direction
    PROXY_UNAVAILABLE = "proxy_unavailable"  # our fault, not the destination's


class OutboundError(Exception):
    def __init__(self, kind: FailureKind) -> None:
        super().__init__(kind.value)
        self.kind = kind


@dataclass(frozen=True)
class OutboundResponse:
    status_code: int
    body: bytes  # as sent (never decompressed), up to the limit
    truncated: bool


# Smokescreen's answers to a refused CONNECT. Other statuses are the proxy's own trouble.
_PROXY_STATUS_KINDS = {
    "407": FailureKind.BLOCKED,
    "502": FailureKind.CONNECTION,
    "504": FailureKind.TIMEOUT,
}


class OutboundTransport:
    def __init__(
        self,
        proxy_url: str,
        *,
        max_response_bytes: int = MAX_RESPONSE_BYTES,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        self._proxy_url = proxy_url
        self._max_response_bytes = max_response_bytes
        self._ssl_context = ssl_context or httpx.create_ssl_context(trust_env=False)

    def send(
        self, url: str, headers: Iterable[tuple[str, str]], body: bytes, timeout_seconds: float
    ) -> OutboundResponse:
        """POST ``body`` unchanged and return whatever the destination answers, redirects
        included. Raises OutboundError if there is no complete answer in time.

        Any error except ``BLOCKED`` may come after the destination received the request.
        """
        progress = _Progress()
        try:
            # Checked again: the stored URL may predate the current rules.
            request = _build_request(validate_destination_url(url), headers, body, progress)
        except InvalidDestinationError:
            raise OutboundError(FailureKind.BLOCKED) from None
        try:
            return asyncio.run(self._exchange(request, timeout_seconds))
        except (TimeoutError, httpx.HTTPError, ssl.SSLError) as exc:
            raise OutboundError(_classify(exc, progress)) from None

    async def _exchange(self, request: httpx.Request, timeout_seconds: float) -> OutboundResponse:
        # asyncio only for this deadline: HTTPX timeouts apply to each read, so a destination
        # sending one byte at a time could otherwise hold the worker indefinitely. The one step
        # it cannot cut short is a stalled lookup of the proxy's own name.
        async with asyncio.timeout(timeout_seconds):
            # The bare transport, not AsyncClient: a client parses redirect targets even when
            # it does not follow them, so a malformed Location would lose the response.
            async with httpx.AsyncHTTPTransport(
                proxy=self._proxy_url, verify=self._ssl_context, trust_env=False
            ) as http:
                response = await http.handle_async_request(request)
                try:
                    return await self._read(response)
                finally:
                    await response.aclose()

    async def _read(self, response: httpx.Response) -> OutboundResponse:
        body = b""
        async for chunk in response.aiter_raw():  # raw: never expand a compressed body
            body += chunk
            if len(body) > self._max_response_bytes:
                break
        limit = self._max_response_bytes
        return OutboundResponse(response.status_code, body[:limit], truncated=len(body) > limit)


class _Progress:
    """Whether the proxy has opened the tunnel, from HTTPCore's ``trace`` events. Before that,
    a failure is the proxy's; after it, the destination's."""

    def __init__(self) -> None:
        self.tunnel_open = False

    async def trace(self, event: str, _info: dict[str, Any]) -> None:
        if event == "proxy.start_tls.started":
            self.tunnel_open = True


def create_outbound_transport(settings: WorkerSettings) -> OutboundTransport:
    if settings.egress_proxy_url is None:
        raise ValueError("EGRESS_PROXY_URL is not configured")
    return OutboundTransport(settings.egress_proxy_url)


def _build_request(
    url: str, headers: Iterable[tuple[str, str]], body: bytes, progress: _Progress
) -> httpx.Request:
    target = httpx.URL(url)
    # latin-1: how captured header bytes were decoded.
    kept = [
        (name.encode("latin-1"), value.encode("latin-1"))
        for name, value in headers
        if name.lower() not in _OWN_HEADERS and not name.lower().startswith(_PROXY_HEADER_PREFIX)
    ]
    # Host is set here because HTTPX would decode an internationalised name to build it, and
    # some names that resolve (emoji, for example) cannot be decoded.
    own = [(b"host", target.netloc), (b"accept-encoding", b"identity")]
    return httpx.Request(
        "POST", target, headers=[*own, *kept], content=body, extensions={"trace": progress.trace}
    )


def _classify(exc: Exception, progress: _Progress) -> FailureKind:
    if isinstance(exc, TimeoutError | httpx.TimeoutException):
        return FailureKind.TIMEOUT
    if isinstance(exc, httpx.ProxyError):  # a refused CONNECT, never a destination's own 407
        return _PROXY_STATUS_KINDS.get(str(exc)[:3], FailureKind.PROXY_UNAVAILABLE)
    if not progress.tunnel_open:
        return FailureKind.PROXY_UNAVAILABLE
    if isinstance(exc, httpx.ProtocolError):
        return FailureKind.PROTOCOL
    return FailureKind.TLS if _is_tls_error(exc) else FailureKind.CONNECTION


def _is_tls_error(exc: BaseException) -> bool:
    current: BaseException | None = exc
    while current is not None:
        if isinstance(current, ssl.SSLError):
            return True
        current = current.__cause__ or current.__context__
    return False
