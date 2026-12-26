"""Turning the check of providers' signatures on and off (ADR-036).

As for signing secrets (ADR-034): every change locks the endpoint row first, so changes take
turns, also with captures, and is written together with its audit record.
"""

import hmac
import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from http import HTTPStatus

from sqlalchemy.ext.asyncio import AsyncSession

from app.common.clock import Clock, utc_now
from app.common.encryption import EncryptedValue, SecretCipher, UndecryptableError
from app.common.errors import AppError
from app.db.tenancy import TenantContext
from app.modules.audit.models import AuditAction
from app.modules.audit.trail import Actor, AuditTrail
from app.modules.endpoints.repository import EndpointRepository
from app.modules.endpoints.service import endpoint_not_found
from app.modules.security.signatures import SignatureProvider
from app.modules.signing.service import OVERLAP, rotation_in_progress
from app.modules.verification.models import EndpointVerificationSecret
from app.modules.verification.repository import VerificationSecretRepository
from app.modules.verification.secrets import encryption_context

UNAVAILABLE_RETRY_AFTER_SECONDS = 60


@dataclass(frozen=True)
class VerificationInfo:
    """What the owner sees. Never a secret."""

    enabled: bool = False
    provider: str | None = None
    secret_created_at: datetime | None = None
    old_secret_expires_at: datetime | None = None
    last_rejected_at: datetime | None = None
    last_rejection_reason: str | None = None


NOT_VERIFYING = VerificationInfo()


def verification_unavailable() -> AppError:
    return AppError(
        "VERIFICATION_UNAVAILABLE",
        "Signatures cannot be checked at the moment; retry later.",
        HTTPStatus.SERVICE_UNAVAILABLE,
        headers={"Retry-After": str(UNAVAILABLE_RETRY_AFTER_SECONDS)},
    )


def _info(secrets: Iterable[EndpointVerificationSecret], now: datetime) -> VerificationInfo:
    current = None
    old_end = None
    for secret in secrets:
        if secret.expires_at is None:
            current = secret
        elif secret.expires_at > now:
            old_end = secret.expires_at
    if current is None:
        return NOT_VERIFYING
    return VerificationInfo(
        enabled=True,
        provider=current.provider,
        secret_created_at=current.created_at,
        old_secret_expires_at=old_end,
        last_rejected_at=current.last_rejected_at,
        last_rejection_reason=current.last_rejection_reason,
    )


class VerificationService:
    def __init__(
        self, session: AsyncSession, cipher: SecretCipher | None, clock: Clock = utc_now
    ) -> None:
        self._session = session
        self._cipher = cipher
        self._clock = clock

    async def info(self, tenant: TenantContext, endpoint_id: uuid.UUID) -> VerificationInfo:
        secrets = await VerificationSecretRepository(self._session, tenant).list_for(endpoint_id)
        return _info(secrets, self._clock())

    async def info_by_endpoint(self, tenant: TenantContext) -> Mapping[uuid.UUID, VerificationInfo]:
        """For the tenant's endpoints that check signatures."""
        grouped: dict[uuid.UUID, list[EndpointVerificationSecret]] = defaultdict(list)
        for secret in await VerificationSecretRepository(self._session, tenant).list_all():
            grouped[secret.endpoint_id].append(secret)
        now = self._clock()
        return {endpoint_id: _info(secrets, now) for endpoint_id, secrets in grouped.items()}

    async def configure(
        self,
        tenant: TenantContext,
        actor: Actor,
        endpoint_id: uuid.UUID,
        provider: SignatureProvider,
        plaintext: str,
        expire_old_now: bool,
    ) -> VerificationInfo:
        """Turn checking on, or replace the secret. The replaced one is accepted for ``OVERLAP``
        more, unless ``expire_old_now``, the provider changes, or it cannot be decrypted: it
        would verify nothing, and every forged request would get 503 instead of 401."""
        await self._lock(tenant, endpoint_id)
        if self._cipher is None:
            raise verification_unavailable()  # lock released by session teardown
        repository = VerificationSecretRepository(self._session, tenant)
        now = self._clock()
        secrets = await repository.list_for(endpoint_id)
        before = _info(secrets, now)
        current = next((s for s in secrets if s.expires_at is None), None)
        stored = None
        if current is not None and current.provider == provider and not expire_old_now:
            stored = self._decrypted(self._cipher, current)
        kept = current if stored is not None else None
        if stored is not None:
            if hmac.compare_digest(stored, plaintext.encode()):
                await self._session.commit()  # PUT repeated: no change, no record
                return before
            # Otherwise the secret that the provider still uses would end.
            if before.old_secret_expires_at is not None:
                raise rotation_in_progress()

        await repository.delete_for(endpoint_id, keep=kept.id if kept else None)
        if kept is not None:
            kept.expires_at = now + OVERLAP
        await self._session.flush()  # before the new row: only one may have no end
        repository.add(self._encrypted(self._cipher, tenant, endpoint_id, provider, plaintext, now))

        action = AuditAction.ENDPOINT_VERIFICATION_ENABLED
        details: dict[str, object] = {"provider": provider.value}
        if current is not None:
            action = AuditAction.ENDPOINT_VERIFICATION_SECRET_REPLACED
            details["expire_old_now"] = kept is None
        AuditTrail(self._session, tenant).record(actor, action, endpoint_id, now, details)
        await self._session.commit()
        return VerificationInfo(True, provider.value, now, now + OVERLAP if kept else None)

    async def remove(self, tenant: TenantContext, actor: Actor, endpoint_id: uuid.UUID) -> None:
        """Stop checking at once. Idempotent: without a secret, no change and no record."""
        await self._lock(tenant, endpoint_id)
        if await VerificationSecretRepository(self._session, tenant).delete_for(endpoint_id):
            AuditTrail(self._session, tenant).record(
                actor, AuditAction.ENDPOINT_VERIFICATION_DISABLED, endpoint_id, self._clock()
            )
        await self._session.commit()

    @staticmethod
    def _decrypted(cipher: SecretCipher, secret: EndpointVerificationSecret) -> bytes | None:
        context = encryption_context(secret.user_id, secret.endpoint_id, secret.id)
        try:
            return cipher.decrypt(EncryptedValue(secret.key_id, secret.ciphertext), context)
        except UndecryptableError:
            return None

    @staticmethod
    def _encrypted(
        cipher: SecretCipher,
        tenant: TenantContext,
        endpoint_id: uuid.UUID,
        provider: SignatureProvider,
        plaintext: str,
        now: datetime,
    ) -> EndpointVerificationSecret:
        secret_id = uuid.uuid4()
        context = encryption_context(tenant.tenant_id, endpoint_id, secret_id)
        value = cipher.encrypt(plaintext.encode(), context)
        return EndpointVerificationSecret(
            id=secret_id,
            endpoint_id=endpoint_id,
            provider=provider.value,
            key_id=value.key_id,
            ciphertext=value.ciphertext,
            created_at=now,
        )

    async def _lock(self, tenant: TenantContext, endpoint_id: uuid.UUID) -> None:
        endpoints = EndpointRepository(self._session, tenant)
        if await endpoints.get_live_for_update(endpoint_id) is None:
            raise endpoint_not_found()  # unknown, deleted, or another tenant's
