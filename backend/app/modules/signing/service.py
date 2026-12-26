"""Creating, rotating and removing an endpoint's signing secret (ADR-034).

Every change locks the endpoint row first, so changes to one endpoint take turns, and is
written together with its audit record (ADR-019).
"""

import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from http import HTTPStatus

from sqlalchemy.ext.asyncio import AsyncSession

from app.common.clock import Clock, utc_now
from app.common.encryption import SecretCipher
from app.common.errors import AppError
from app.db.tenancy import TenantContext
from app.modules.audit.models import AuditAction
from app.modules.audit.trail import Actor, AuditTrail
from app.modules.endpoints.repository import EndpointRepository
from app.modules.endpoints.service import endpoint_not_found
from app.modules.signing.models import EndpointSigningSecret
from app.modules.signing.repository import SigningSecretRepository
from app.modules.signing.secrets import display_secret, encryption_context, generate_secret

# How long a replaced secret keeps signing, so that receivers can change over.
OVERLAP = timedelta(hours=24)


@dataclass(frozen=True)
class SigningInfo:
    """What the owner sees of an endpoint's signing. Never a secret."""

    enabled: bool = False
    secret_created_at: datetime | None = None
    old_secret_expires_at: datetime | None = None


NOT_SIGNING = SigningInfo()


@dataclass(frozen=True)
class IssuedSigningSecret:
    """The only time the plaintext leaves the service."""

    secret: str = field(repr=False)
    info: SigningInfo


def signing_unavailable() -> AppError:
    return AppError(
        "SIGNING_UNAVAILABLE",
        "Signing secrets are not configured on this server.",
        HTTPStatus.SERVICE_UNAVAILABLE,
    )


def rotation_in_progress() -> AppError:
    return AppError(
        "ROTATION_IN_PROGRESS",
        "The previous secret is still valid. Wait until it expires, or set expire_old_now to"
        " end every older secret at once.",
        HTTPStatus.CONFLICT,
    )


def _info(secrets: Iterable[EndpointSigningSecret], now: datetime) -> SigningInfo:
    current = None
    old_end = None
    for secret in secrets:
        if secret.expires_at is None:
            current = secret
        elif secret.expires_at > now:
            old_end = secret.expires_at
    if current is None:
        return NOT_SIGNING
    return SigningInfo(True, current.created_at, old_end)


def _encrypted(
    cipher: SecretCipher,
    tenant: TenantContext,
    endpoint_id: uuid.UUID,
    plaintext: bytes,
    now: datetime,
) -> EndpointSigningSecret:
    secret_id = uuid.uuid4()
    value = cipher.encrypt(plaintext, encryption_context(tenant.tenant_id, endpoint_id, secret_id))
    return EndpointSigningSecret(
        id=secret_id,
        endpoint_id=endpoint_id,
        key_id=value.key_id,
        ciphertext=value.ciphertext,
        created_at=now,
    )


class SigningService:
    def __init__(
        self, session: AsyncSession, cipher: SecretCipher | None, clock: Clock = utc_now
    ) -> None:
        self._session = session
        self._cipher = cipher
        self._clock = clock

    async def info(self, tenant: TenantContext, endpoint_id: uuid.UUID) -> SigningInfo:
        secrets = await SigningSecretRepository(self._session, tenant).list_for(endpoint_id)
        return _info(secrets, self._clock())

    async def info_by_endpoint(self, tenant: TenantContext) -> Mapping[uuid.UUID, SigningInfo]:
        """For the tenant's endpoints that have a secret; the others are not signing."""
        grouped: dict[uuid.UUID, list[EndpointSigningSecret]] = defaultdict(list)
        for secret in await SigningSecretRepository(self._session, tenant).list_all():
            grouped[secret.endpoint_id].append(secret)
        now = self._clock()
        return {endpoint_id: _info(secrets, now) for endpoint_id, secrets in grouped.items()}

    async def issue(
        self, tenant: TenantContext, actor: Actor, endpoint_id: uuid.UUID, expire_old_now: bool
    ) -> IssuedSigningSecret:
        """Create the endpoint's secret, or replace it. The replaced one signs for ``OVERLAP``
        more, unless ``expire_old_now``."""
        await self._lock(tenant, endpoint_id)
        if self._cipher is None:
            raise signing_unavailable()  # lock released by session teardown
        repository = SigningSecretRepository(self._session, tenant)
        now = self._clock()
        secrets = await repository.list_for(endpoint_id)
        before = _info(secrets, now)
        # Otherwise a second click would end the secret that the receiver still uses.
        if before.old_secret_expires_at is not None and not expire_old_now:
            raise rotation_in_progress()

        current = next((s for s in secrets if s.expires_at is None), None)
        kept = None if expire_old_now else current
        await repository.delete_for(endpoint_id, keep=kept.id if kept else None)
        if kept is not None:
            kept.expires_at = now + OVERLAP
        await self._session.flush()  # before the new row: only one may have no end
        plaintext = generate_secret()
        repository.add(_encrypted(self._cipher, tenant, endpoint_id, plaintext, now))

        rotated = current is not None
        action = (
            AuditAction.ENDPOINT_SIGNING_SECRET_ROTATED
            if rotated
            else AuditAction.ENDPOINT_SIGNING_SECRET_CREATED
        )
        details = {"expire_old_now": expire_old_now} if rotated else None
        AuditTrail(self._session, tenant).record(actor, action, endpoint_id, now, details)
        await self._session.commit()
        info = SigningInfo(True, now, now + OVERLAP if kept else None)
        return IssuedSigningSecret(display_secret(plaintext), info)

    async def remove(self, tenant: TenantContext, actor: Actor, endpoint_id: uuid.UUID) -> None:
        """Stop signing at once. Idempotent: without a secret, no change and no record."""
        await self._lock(tenant, endpoint_id)
        if await SigningSecretRepository(self._session, tenant).delete_for(endpoint_id):
            AuditTrail(self._session, tenant).record(
                actor, AuditAction.ENDPOINT_SIGNING_SECRET_REMOVED, endpoint_id, self._clock()
            )
        await self._session.commit()

    async def _lock(self, tenant: TenantContext, endpoint_id: uuid.UUID) -> None:
        endpoints = EndpointRepository(self._session, tenant)
        if await endpoints.get_live_for_update(endpoint_id) is None:
            raise endpoint_not_found()  # unknown, deleted, or another tenant's
