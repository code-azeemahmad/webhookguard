"""Endpoint use cases (ADR-018). Services commit before returning (ADR-012)."""

import math
from dataclasses import dataclass
from http import HTTPStatus

from pydantic import TypeAdapter, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.clock import Clock, utc_now
from app.common.config import Settings
from app.common.errors import AppError
from app.common.text import DisplayName
from app.db.tenancy import TenantContext
from app.modules.endpoints.capture import build_capture_url, generate_capture_token
from app.modules.endpoints.destinations import InvalidDestinationError, validate_destination_url
from app.modules.endpoints.models import (
    MAX_ATTEMPTS,
    MAX_TIMEOUT_SECONDS,
    MIN_ATTEMPTS,
    MIN_TIMEOUT_SECONDS,
    WebhookEndpoint,
)
from app.modules.endpoints.repository import EndpointRepository

# Provisional (ADR-018): bounds per-tenant resource use until quotas are decided (T044).
MAX_ENDPOINTS_PER_USER = 100
_DISPLAY_NAME = TypeAdapter(DisplayName)


@dataclass(frozen=True)
class EndpointDefaults:
    public_origin: str
    max_attempts: int
    timeout_seconds: int

    @classmethod
    def from_settings(cls, settings: Settings) -> "EndpointDefaults":
        return cls(
            public_origin=settings.public_origin,
            max_attempts=settings.default_retry_limit,
            # Endpoints store whole seconds; round up so the default never shortens.
            timeout_seconds=math.ceil(settings.default_delivery_timeout),
        )


@dataclass(frozen=True)
class CreatedEndpoint:
    endpoint: WebhookEndpoint
    capture_token: str  # plaintext; returned once
    capture_url: str


def endpoint_limit_reached() -> AppError:
    return AppError(
        "ENDPOINT_LIMIT_REACHED",
        f"At most {MAX_ENDPOINTS_PER_USER} endpoints; delete one to create another.",
        HTTPStatus.CONFLICT,
    )


def invalid_destination(exc: InvalidDestinationError) -> AppError:
    return AppError("INVALID_DESTINATION", str(exc), HTTPStatus.UNPROCESSABLE_ENTITY)


def invalid_settings(message: str) -> AppError:
    return AppError("INVALID_ENDPOINT_SETTINGS", message, HTTPStatus.UNPROCESSABLE_ENTITY)


@dataclass(frozen=True)
class _ValidatedInput:
    name: str
    destination_url: str
    max_attempts: int
    timeout_seconds: int


def _in_range(value: int, low: int, high: int, field: str) -> int:
    if not low <= value <= high:
        raise invalid_settings(f"{field} must be between {low} and {high}.")
    return value


class EndpointService:
    def __init__(
        self, session: AsyncSession, defaults: EndpointDefaults, clock: Clock = utc_now
    ) -> None:
        self._session = session
        self._defaults = defaults
        self._clock = clock

    def _validate(
        self,
        name: str,
        destination_url: str,
        max_attempts: int | None,
        timeout_seconds: int | None,
    ) -> _ValidatedInput:
        """Same rules as the API schema, for callers that do not go through it (ADR-018)."""
        try:
            valid_name = _DISPLAY_NAME.validate_python(name)
        except ValidationError:
            raise invalid_settings("Name must be 1-100 printable characters.") from None
        try:
            destination = validate_destination_url(destination_url)
        except InvalidDestinationError as exc:
            raise invalid_destination(exc) from None
        attempts = self._defaults.max_attempts if max_attempts is None else max_attempts
        timeout = self._defaults.timeout_seconds if timeout_seconds is None else timeout_seconds
        return _ValidatedInput(
            name=valid_name,
            destination_url=destination,
            max_attempts=_in_range(attempts, MIN_ATTEMPTS, MAX_ATTEMPTS, "max_attempts"),
            timeout_seconds=_in_range(
                timeout, MIN_TIMEOUT_SECONDS, MAX_TIMEOUT_SECONDS, "timeout_seconds"
            ),
        )

    async def create(
        self,
        tenant: TenantContext,
        name: str,
        destination_url: str,
        max_attempts: int | None,
        timeout_seconds: int | None,
    ) -> CreatedEndpoint:
        valid = self._validate(name, destination_url, max_attempts, timeout_seconds)
        endpoints = EndpointRepository(self._session, tenant)
        await endpoints.lock_tenant()
        if await endpoints.count_live() >= MAX_ENDPOINTS_PER_USER:
            raise endpoint_limit_reached()  # lock released by session teardown

        now = self._clock()
        token = generate_capture_token()
        endpoint = WebhookEndpoint(
            name=valid.name,
            capture_token_hash=token.token_hash,
            capture_token_prefix=token.display_prefix,
            destination_url=valid.destination_url,
            max_attempts=valid.max_attempts,
            timeout_seconds=valid.timeout_seconds,
            created_at=now,
            updated_at=now,
        )
        endpoints.add(endpoint)
        await self._session.commit()
        return CreatedEndpoint(
            endpoint=endpoint,
            capture_token=token.plaintext,
            capture_url=build_capture_url(self._defaults.public_origin, token.plaintext),
        )
