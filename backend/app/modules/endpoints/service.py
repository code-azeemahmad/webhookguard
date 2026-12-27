"""Endpoint use cases (ADR-018). Services commit before returning (ADR-012).

Every change is written together with its audit record (ADR-019); requests that change
nothing record nothing.
"""

import math
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, fields
from datetime import datetime
from http import HTTPStatus

from pydantic import TypeAdapter, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.clock import Clock, utc_now
from app.common.config import Settings
from app.common.errors import AppError, session_required
from app.common.text import DisplayName
from app.db.tenancy import TenantContext
from app.modules.audit.models import ActorType, AuditAction
from app.modules.audit.trail import Actor, AuditTrail
from app.modules.endpoints.audit import EndpointSettings, changed_details, created_details
from app.modules.endpoints.capture import build_capture_url, generate_capture_token
from app.modules.endpoints.dedupe import (
    DedupeSettings,
    InvalidDedupeSettingsError,
    validate_dedupe,
)
from app.modules.endpoints.destinations import InvalidDestinationError, validate_destination_url
from app.modules.endpoints.hidden_fields import (
    InvalidHiddenFieldsError,
    validate_hidden_fields,
)
from app.modules.endpoints.models import (
    MAX_ATTEMPTS,
    MAX_TIMEOUT_SECONDS,
    MIN_ATTEMPTS,
    MIN_TIMEOUT_SECONDS,
    DedupeStrategy,
    WebhookEndpoint,
)
from app.modules.endpoints.repository import EndpointRepository
from app.modules.signing.repository import SigningSecretRepository
from app.modules.verification.repository import VerificationSecretRepository

# Provisional (ADR-018): bounds per-tenant resource use until quotas are decided (T044).
MAX_ENDPOINTS_PER_USER = 100
_DISPLAY_NAME = TypeAdapter(DisplayName)
NO_DEDUPE = DedupeSettings(DedupeStrategy.NONE)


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
class EndpointUpdate:
    """Fields to change; None means "leave as is"."""

    name: str | None = None
    destination_url: str | None = None
    max_attempts: int | None = None
    timeout_seconds: int | None = None
    # Strategy and header are replaced together.
    dedupe: DedupeSettings | None = None
    # The whole list; an empty one hides nothing beyond the built-in names.
    hidden_fields: Sequence[str] | None = None

    @property
    def is_empty(self) -> bool:
        return all(getattr(self, f.name) is None for f in fields(self))


@dataclass(frozen=True)
class IssuedEndpoint:
    """An endpoint with its plaintext capture token: returned on creation and rotation only."""

    endpoint: WebhookEndpoint
    capture_token: str
    capture_url: str


def endpoint_not_found() -> AppError:
    return AppError(
        "ENDPOINT_NOT_FOUND", "The requested endpoint does not exist.", HTTPStatus.NOT_FOUND
    )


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


# Same rules as the API schema, for callers that do not go through it (ADR-018).
def _valid_name(name: str) -> str:
    try:
        return _DISPLAY_NAME.validate_python(name)
    except ValidationError:
        raise invalid_settings("Name must be 1-100 printable characters.") from None


def _valid_destination(url: str) -> str:
    try:
        return validate_destination_url(url)
    except InvalidDestinationError as exc:
        raise invalid_destination(exc) from None


def _in_range(value: int, low: int, high: int, field: str) -> int:
    if not low <= value <= high:
        raise invalid_settings(f"{field} must be between {low} and {high}.")
    return value


def _valid_attempts(value: int) -> int:
    return _in_range(value, MIN_ATTEMPTS, MAX_ATTEMPTS, "max_attempts")


def _valid_timeout(value: int) -> int:
    return _in_range(value, MIN_TIMEOUT_SECONDS, MAX_TIMEOUT_SECONDS, "timeout_seconds")


def _valid_dedupe(dedupe: DedupeSettings) -> DedupeSettings:
    try:
        return validate_dedupe(dedupe.strategy, dedupe.header)
    except InvalidDedupeSettingsError as exc:
        raise invalid_settings(str(exc)) from None


def _valid_hidden_fields(names: Sequence[str]) -> list[str]:
    try:
        return validate_hidden_fields(names)
    except InvalidHiddenFieldsError as exc:
        raise invalid_settings(str(exc)) from None


def _validated(update: EndpointUpdate) -> EndpointUpdate:
    """Validate and normalise the given fields; runs before any row is locked."""
    if update.is_empty:  # before the lookup: an empty request is invalid for any ID
        raise invalid_settings("Provide at least one field to change.")

    def check[T](value: T | None, validate: Callable[[T], T]) -> T | None:
        return None if value is None else validate(value)

    return EndpointUpdate(
        name=check(update.name, _valid_name),
        destination_url=check(update.destination_url, _valid_destination),
        max_attempts=check(update.max_attempts, _valid_attempts),
        timeout_seconds=check(update.timeout_seconds, _valid_timeout),
        dedupe=check(update.dedupe, _valid_dedupe),
        hidden_fields=check(update.hidden_fields, _valid_hidden_fields),
    )


def _apply(current: EndpointSettings, update: EndpointUpdate) -> EndpointSettings:
    """The settings after applying an already validated update."""
    return EndpointSettings(
        name=current.name if update.name is None else update.name,
        destination_url=(
            current.destination_url if update.destination_url is None else update.destination_url
        ),
        max_attempts=current.max_attempts if update.max_attempts is None else update.max_attempts,
        timeout_seconds=(
            current.timeout_seconds if update.timeout_seconds is None else update.timeout_seconds
        ),
        dedupe_strategy=(
            current.dedupe_strategy if update.dedupe is None else update.dedupe.strategy
        ),
        dedupe_header=current.dedupe_header if update.dedupe is None else update.dedupe.header,
        hidden_fields=(
            current.hidden_fields if update.hidden_fields is None else list(update.hidden_fields)
        ),
    )


class EndpointService:
    def __init__(
        self, session: AsyncSession, defaults: EndpointDefaults, clock: Clock = utc_now
    ) -> None:
        self._session = session
        self._defaults = defaults
        self._clock = clock

    def _endpoints(self, tenant: TenantContext) -> EndpointRepository:
        return EndpointRepository(self._session, tenant)

    async def _locked(self, tenant: TenantContext, endpoint_id: uuid.UUID) -> WebhookEndpoint:
        endpoint = await self._endpoints(tenant).get_live_for_update(endpoint_id)
        if endpoint is None:
            raise endpoint_not_found()  # unknown, deleted, or another tenant's
        return endpoint

    def _issued(self, endpoint: WebhookEndpoint, token: str) -> IssuedEndpoint:
        url = build_capture_url(self._defaults.public_origin, token)
        return IssuedEndpoint(endpoint=endpoint, capture_token=token, capture_url=url)

    async def _commit_with_audit(
        self,
        tenant: TenantContext,
        actor: Actor,
        action: AuditAction,
        endpoint: WebhookEndpoint,
        now: datetime,
        details: dict[str, object] | None = None,
    ) -> None:
        AuditTrail(self._session, tenant).record(actor, action, endpoint.id, now, details)
        await self._session.commit()

    async def create(
        self,
        tenant: TenantContext,
        actor: Actor,
        name: str,
        destination_url: str,
        max_attempts: int | None,
        timeout_seconds: int | None,
        dedupe: DedupeSettings = NO_DEDUPE,
        hidden_fields: Sequence[str] = (),
    ) -> IssuedEndpoint:
        valid_dedupe = _valid_dedupe(dedupe)
        settings = EndpointSettings(
            name=_valid_name(name),
            destination_url=_valid_destination(destination_url),
            max_attempts=_valid_attempts(
                self._defaults.max_attempts if max_attempts is None else max_attempts
            ),
            timeout_seconds=_valid_timeout(
                self._defaults.timeout_seconds if timeout_seconds is None else timeout_seconds
            ),
            dedupe_strategy=valid_dedupe.strategy,
            dedupe_header=valid_dedupe.header,
            hidden_fields=_valid_hidden_fields(hidden_fields),
        )
        endpoints = self._endpoints(tenant)
        await endpoints.lock_tenant()
        if await endpoints.count_live() >= MAX_ENDPOINTS_PER_USER:
            raise endpoint_limit_reached()  # lock released by session teardown

        now = self._clock()
        token = generate_capture_token()
        endpoint = WebhookEndpoint(
            name=settings.name,
            capture_token_hash=token.token_hash,
            capture_token_prefix=token.display_prefix,
            destination_url=settings.destination_url,
            max_attempts=settings.max_attempts,
            timeout_seconds=settings.timeout_seconds,
            dedupe_strategy=settings.dedupe_strategy,
            dedupe_header=settings.dedupe_header,
            hidden_fields=settings.hidden_fields,
            created_at=now,
            updated_at=now,
        )
        endpoints.add(endpoint)
        await self._session.flush()  # assigns endpoint.id for the audit record
        await self._commit_with_audit(
            tenant, actor, AuditAction.ENDPOINT_CREATED, endpoint, now, created_details(settings)
        )
        return self._issued(endpoint, token.plaintext)

    async def list_endpoints(self, tenant: TenantContext) -> Sequence[WebhookEndpoint]:
        return await self._endpoints(tenant).list_live()

    async def get(self, tenant: TenantContext, endpoint_id: uuid.UUID) -> WebhookEndpoint:
        endpoint = await self._endpoints(tenant).get_live(endpoint_id)
        if endpoint is None:
            raise endpoint_not_found()
        return endpoint

    async def update(
        self, tenant: TenantContext, actor: Actor, endpoint_id: uuid.UUID, update: EndpointUpdate
    ) -> WebhookEndpoint:
        valid = _validated(update)  # no lock is held while rejecting input
        endpoint = await self._locked(tenant, endpoint_id)
        before = EndpointSettings.of(endpoint)
        after = _apply(before, valid)
        details = changed_details(before, after)
        if not details:
            await self._session.commit()  # releases the row lock
            return endpoint
        # Otherwise a leaked key could send the endpoint's past events, by replaying them, to a
        # server of its own (ADR-033). Repeating the current URL is no change.
        if after.destination_url != before.destination_url and actor.type != ActorType.SESSION:
            raise session_required()  # lock released by session teardown

        now = self._clock()
        endpoint.name = after.name
        endpoint.destination_url = after.destination_url
        endpoint.max_attempts = after.max_attempts
        endpoint.timeout_seconds = after.timeout_seconds
        endpoint.dedupe_strategy = after.dedupe_strategy
        endpoint.dedupe_header = after.dedupe_header
        endpoint.hidden_fields = after.hidden_fields
        endpoint.updated_at = now
        await self._commit_with_audit(
            tenant, actor, AuditAction.ENDPOINT_UPDATED, endpoint, now, details
        )
        return endpoint

    async def pause(
        self, tenant: TenantContext, actor: Actor, endpoint_id: uuid.UUID
    ) -> WebhookEndpoint:
        endpoint = await self._locked(tenant, endpoint_id)
        if endpoint.paused_at is not None:  # idempotent: no change, no record
            await self._session.commit()
            return endpoint
        now = self._clock()
        endpoint.paused_at = now
        endpoint.updated_at = now
        await self._commit_with_audit(tenant, actor, AuditAction.ENDPOINT_PAUSED, endpoint, now)
        return endpoint

    async def resume(
        self, tenant: TenantContext, actor: Actor, endpoint_id: uuid.UUID
    ) -> WebhookEndpoint:
        endpoint = await self._locked(tenant, endpoint_id)
        if endpoint.paused_at is None:  # idempotent: no change, no record
            await self._session.commit()
            return endpoint
        now = self._clock()
        endpoint.paused_at = None
        endpoint.updated_at = now
        await self._commit_with_audit(tenant, actor, AuditAction.ENDPOINT_RESUMED, endpoint, now)
        return endpoint

    async def rotate_token(
        self, tenant: TenantContext, actor: Actor, endpoint_id: uuid.UUID
    ) -> IssuedEndpoint:
        endpoint = await self._locked(tenant, endpoint_id)
        now = self._clock()
        token = generate_capture_token()
        endpoint.capture_token_hash = token.token_hash  # the old token stops resolving
        endpoint.capture_token_prefix = token.display_prefix
        endpoint.updated_at = now
        await self._commit_with_audit(
            tenant,
            actor,
            AuditAction.ENDPOINT_TOKEN_ROTATED,
            endpoint,
            now,
            {"capture_token_prefix": token.display_prefix},
        )
        return self._issued(endpoint, token.plaintext)

    async def delete(self, tenant: TenantContext, actor: Actor, endpoint_id: uuid.UUID) -> None:
        """Soft delete (ADR-018): the token stops resolving at once; history is kept, secrets
        are not (ADR-034, ADR-036)."""
        endpoint = await self._locked(tenant, endpoint_id)
        await SigningSecretRepository(self._session, tenant).delete_for(endpoint_id)
        await VerificationSecretRepository(self._session, tenant).delete_for(endpoint_id)
        now = self._clock()
        endpoint.deleted_at = now
        endpoint.updated_at = now
        await self._commit_with_audit(
            tenant, actor, AuditAction.ENDPOINT_DELETED, endpoint, now, {"name": endpoint.name}
        )
