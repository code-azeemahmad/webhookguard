"""Domain error type, error-code mapping, and handlers producing the API error envelope."""

import logging
from collections.abc import Mapping
from http import HTTPStatus

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.common.envelope import failure

logger = logging.getLogger(__name__)

INTERNAL_ERROR_MESSAGE = "An internal error occurred."
GENERIC_HTTP_ERROR_MESSAGE = "Request failed."
FALLBACK_ERROR_CODE = "HTTP_ERROR"
UNMATCHED_ROUTE = "unmatched"
MIN_ERROR_STATUS = 400
OVERLOADED_RETRY_AFTER_SECONDS = 5

# Explicit, part of the public API contract; independent of Python's HTTPStatus member names.
ERROR_CODES: dict[int, str] = {
    400: "BAD_REQUEST",
    401: "UNAUTHORIZED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    409: "CONFLICT",
    410: "GONE",
    413: "PAYLOAD_TOO_LARGE",
    415: "UNSUPPORTED_MEDIA_TYPE",
    422: "VALIDATION_ERROR",
    429: "RATE_LIMITED",
    500: "INTERNAL_ERROR",
    503: "SERVICE_UNAVAILABLE",
}


class AppError(Exception):
    """Domain error mapped to a stable API error code."""

    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = HTTPStatus.BAD_REQUEST,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        if status_code < MIN_ERROR_STATUS:
            raise ValueError(f"AppError status_code must be >= {MIN_ERROR_STATUS}")
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.headers = dict(headers) if headers else None


def session_required() -> AppError:
    """For what a leaked API key must not be able to do."""
    return AppError(
        "SESSION_REQUIRED", "This operation requires a dashboard session.", HTTPStatus.FORBIDDEN
    )


def error_code_for_status(status_code: int) -> str:
    return ERROR_CODES.get(status_code, FALLBACK_ERROR_CODE)


def _default_message(status_code: int) -> str:
    try:
        return HTTPStatus(status_code).phrase
    except ValueError:
        return GENERIC_HTTP_ERROR_MESSAGE


def route_template(scope: Scope) -> str:
    """Route template (e.g. /webhooks/in/{token}), never the concrete path with secrets."""
    # An included router's own route lacks the router's prefix; FastAPI keeps the full one here.
    route = scope.get("fastapi", {}).get("effective_route_context") or scope.get("route")
    path = getattr(route, "path", None)
    return path if isinstance(path, str) else UNMATCHED_ROUTE


async def _app_error_handler(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, AppError)  # noqa: S101 - guaranteed by registration
    return JSONResponse(
        failure(exc.code, exc.message), status_code=exc.status_code, headers=exc.headers
    )


async def _no_free_connection_handler(request: Request, _: Exception) -> JSONResponse:
    """More requests than the database pool serves within DB_POOL_TIMEOUT (T062)."""
    # Without the traceback: this happens to every request while the overload lasts.
    logger.warning("database_connections_exhausted", extra={"route": route_template(request.scope)})
    return JSONResponse(
        failure("SERVICE_BUSY", "Server is busy; retry shortly."),
        status_code=HTTPStatus.SERVICE_UNAVAILABLE,
        headers={"Retry-After": str(OVERLOADED_RETRY_AFTER_SECONDS)},
    )


async def _http_exception_handler(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)  # noqa: S101
    message = exc.detail if isinstance(exc.detail, str) else _default_message(exc.status_code)
    return JSONResponse(
        failure(error_code_for_status(exc.status_code), message),
        status_code=exc.status_code,
        headers=exc.headers,
    )


async def _validation_error_handler(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)  # noqa: S101
    # Deliberately omit "input": it can echo secrets or payload content back to clients.
    details = [
        {"loc": list(err["loc"]), "msg": err["msg"], "type": err["type"]} for err in exc.errors()
    ]
    return JSONResponse(
        failure("VALIDATION_ERROR", "Request validation failed.", details),
        status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
    )


class UnhandledErrorMiddleware:
    """Converts unexpected exceptions into the 500 envelope without re-raising.

    Registered as the innermost user middleware so that outer middleware (correlation IDs,
    T061) still wraps the error log and response. Starlette's catch-all ``Exception`` handler
    is avoided because it re-raises to the server, producing a duplicate unredacted traceback.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        response_started = False

        async def tracking_send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, receive, tracking_send)
        except Exception as exc:
            logger.error(
                "unhandled_exception",
                exc_info=exc,
                extra={"method": scope.get("method"), "route": route_template(scope)},
            )
            if response_started:
                raise
            response = JSONResponse(
                failure("INTERNAL_ERROR", INTERNAL_ERROR_MESSAGE),
                status_code=HTTPStatus.INTERNAL_SERVER_ERROR,
            )
            await response(scope, receive, send)


def register_exception_handlers(app: FastAPI) -> None:
    """Register handlers. Call before adding any other middleware (keeps this one innermost)."""
    app.add_exception_handler(AppError, _app_error_handler)
    app.add_exception_handler(PoolTimeoutError, _no_free_connection_handler)
    app.add_exception_handler(StarletteHTTPException, _http_exception_handler)
    app.add_exception_handler(RequestValidationError, _validation_error_handler)
    app.add_middleware(UnhandledErrorMiddleware)
