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
from app.modules.ingestion.request_capture import HOP_BY_HOP_HEADERS, header_key

MAX_RESPONSE_BYTES = 65_536
# Set here for each request. Anything else describing the connection is dropped.
_OWN_HEADERS = HOP_BY_HOP_HEADERS | {"host", "accept-encoding"}
_PROXY_HEADER_PREFIX = "proxy-"


class FailureKind(StrEnum):
    """Why no response was obtained. Values are logged and stored (ADR-028)."""

    BLOCKED = "blocked"  # the destination is not allowed (URL, port or resolved address)
    TIMEOUT = "timeout"
    CONNECTION = "connection"  # DNS failure, refused, reset
    TLS = "tls"
    PROTOCOL = "protocol"  # not valid HTTP, in either direction
    # Our fault, not the destination's. The tunnel never opened, so nothing was sent.
    PROXY_UNAVAILABLE = "proxy_unavailable"


class OutboundError(Exception):
    def __init__(self, kind: FailureKind) -> None:
        super().__init__(kind.value)
        self.kind = kind


@dataclass(frozen=True)
class OutboundResponse:
    status_code: int
    body: bytes  # as sent (never decompressed), up to the limit
    truncated: bool
    headers: tuple[tuple[str, str], ...] = ()


# Smokescreen's answers to a refused CONNECT. Only its denial means ``BLOCKED``, which gives the
# event up (ADR-030): a wrong EGRESS_PROXY_URL can also answer 4xx, to every event. Any other 4xx
# but 429 may be about the destination, so it costs an attempt; the rest is the proxy's trouble.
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
        self,
        url: str,
        headers: Iterable[tuple[str, str]],
        body: bytes,
        timeout_seconds: float,
        query_string: str = "",
    ) -> OutboundResponse:
        """POST ``body`` unchanged and return whatever the destination answers, redirects
        included. Raises OutboundError if no answer arrives in time. Once the status and
        headers are here they are the answer, even if the body then stalls or breaks off.

        ``query_string`` (already percent-encoded) follows the URL's own query. Any error
        except ``BLOCKED`` and ``PROXY_UNAVAILABLE`` may come after the destination received
        the request.
        """
        progress = _Progress()
        try:
            # Checked again: the stored URL may predate the current rules.
            checked = validate_destination_url(url)
            if b":" in httpx.URL(checked).raw_host:
                # HTTPCore sends IPv6 literals to the proxy without their brackets.
                raise InvalidDestinationError("IPv6 literals are not supported")
            target = _with_query(checked, query_string)
            request = _build_request(target, headers, body, progress)
        except InvalidDestinationError:
            raise OutboundError(FailureKind.BLOCKED) from None
        try:
            asyncio.run(self._exchange(request, timeout_seconds, progress))
        except (TimeoutError, httpx.HTTPError, ssl.SSLError) as exc:
            if progress.answer is not None:
                return progress.answer
            raise OutboundError(_classify(exc, progress)) from None
        if progress.answer is None:  # pragma: no cover - set by every completed exchange
            raise OutboundError(FailureKind.PROTOCOL)
        return progress.answer

    async def _exchange(
        self, request: httpx.Request, timeout_seconds: float, progress: "_Progress"
    ) -> None:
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
                    await self._read(response, progress)
                finally:
                    await response.aclose()

    async def _read(self, response: httpx.Response, progress: "_Progress") -> None:
        limit = self._max_response_bytes
        headers = tuple(
            (name.decode("latin-1"), value.decode("latin-1"))
            for name, value in response.headers.raw
        )
        body = b""
        progress.answer = OutboundResponse(response.status_code, body, True, headers)
        async for chunk in response.aiter_raw():  # raw: never expand a compressed body
            body += chunk
            progress.answer = OutboundResponse(response.status_code, body[:limit], True, headers)
            if len(body) > limit:
                return
        progress.answer = OutboundResponse(response.status_code, body, False, headers)


class _Progress:
    """How far the exchange got. Until the proxy has opened the tunnel (known from HTTPCore's
    ``trace`` events) a failure is the proxy's; after it, the destination's."""

    def __init__(self) -> None:
        self.tunnel_open = False
        self.answer: OutboundResponse | None = None  # as much of it as has arrived

    async def trace(self, event: str, _info: dict[str, Any]) -> None:
        if event == "proxy.start_tls.started":
            self.tunnel_open = True


def create_outbound_transport(settings: WorkerSettings) -> OutboundTransport:
    if settings.egress_proxy_url is None:
        raise ValueError("EGRESS_PROXY_URL is not configured")
    return OutboundTransport(settings.egress_proxy_url)


def _describes_connection(key: str) -> bool:
    return key in _OWN_HEADERS or key.startswith(_PROXY_HEADER_PREFIX)


def _with_query(url: str, query_string: str) -> str:
    """After validation, because the URL's length limit does not apply to a captured query."""
    if not query_string:
        return url
    return f"{url}{'&' if '?' in url else '?'}{query_string}"


def _build_request(
    url: str, headers: Iterable[tuple[str, str]], body: bytes, progress: _Progress
) -> httpx.Request:
    target = httpx.URL(url)
    # latin-1: how captured header bytes were decoded.
    kept = [
        (name.encode("latin-1"), value.encode("latin-1"))
        for name, value in headers
        if not _describes_connection(header_key(name))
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
        status = str(exc)[:3]
        refused = status.startswith("4") and status != "429"
        default = FailureKind.CONNECTION if refused else FailureKind.PROXY_UNAVAILABLE
        return _PROXY_STATUS_KINDS.get(status, default)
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
