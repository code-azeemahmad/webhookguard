"""One ID, one access log line and one measurement per request (T061, T060, ADR-039)."""

import logging
import re
import time
import uuid

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.metrics import ApiMetrics
from app.common.errors import route_template
from app.common.logging import correlation_id_var

logger = logging.getLogger(__name__)

# Nginx sets it on every request and overwrites what a client sends (proxy_headers.conf).
INCOMING_ID_HEADER = "x-wg-request-id"
RESPONSE_ID_HEADER = "X-Request-ID"
_NGINX_ID = re.compile(r"[0-9a-f]{32}")
# Any other method is the client's own text.
_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})
_HEALTH_ROUTES = frozenset({"/health", "/health/ready"})
_HTTP_OK = 200


class RequestLogMiddleware:
    """Outermost middleware, so that every log line of a request carries its ID.

    Paths, query strings, addresses and headers are never logged: they can hold capture tokens
    and other secrets.
    """

    def __init__(self, app: ASGIApp, metrics: ApiMetrics) -> None:
        self.app = app
        self._metrics = metrics

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        presented = Headers(scope=scope).get(INCOMING_ID_HEADER, "")
        correlation_id = presented if _NGINX_ID.fullmatch(presented) else uuid.uuid4().hex
        status: int | None = None
        completed = False
        client_left = False

        async def tracking_receive() -> Message:
            nonlocal client_left
            message = await receive()
            if message["type"] == "http.disconnect" and not completed:
                client_left = True
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal status, completed
            if message["type"] == "http.response.start":
                status = message["status"]
                MutableHeaders(scope=message)[RESPONSE_ID_HEADER] = correlation_id
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                completed = True

        # Never reset: every request runs in a task, and so a context, of its own, and the server
        # may still log an error after this returns.
        correlation_id_var.set(correlation_id)
        started = time.perf_counter()
        try:
            await self.app(scope, tracking_receive, tracking_send)
        finally:
            completed = completed and not client_left
            route = route_template(scope)
            if not (completed and status == _HTTP_OK and route in _HEALTH_ROUTES):
                method = scope["method"] if scope["method"] in _METHODS else "OTHER"
                seconds = time.perf_counter() - started
                self._metrics.observe(method, route, status, seconds)
                logger.info(
                    "http_request",
                    extra={
                        "method": method,
                        "route": route,
                        "status": status,  # None: no answer was sent
                        "completed": completed,
                        "duration_ms": round(seconds * 1000),
                    },
                )
