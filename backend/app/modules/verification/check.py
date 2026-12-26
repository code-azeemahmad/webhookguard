"""Checks a capture's signature against the endpoint's secrets (ADR-021, ADR-036)."""

import asyncio
import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.encryption import EncryptedValue, SecretCipher, UndecryptableError
from app.db.tenancy import TenantContext
from app.modules.security.signatures import (
    SignatureOutcome,
    SignatureProvider,
    SignedRequest,
    SigningSecret,
    get_verifier,
)
from app.modules.verification.models import EndpointVerificationSecret
from app.modules.verification.repository import VerificationSecretRepository
from app.modules.verification.secrets import encryption_context

logger = logging.getLogger(__name__)

# Forged requests must not cost a write each.
REJECTION_NOTE_INTERVAL = timedelta(minutes=1)
# The sender waits for this note, which only informs the owner.
NOTE_LOCK_TIMEOUT_MS = 500
# With several secrets, the outcome nearest to acceptance says most (ADR-021).
_BEST_FIRST = (
    SignatureOutcome.VERIFIED,
    SignatureOutcome.EXPIRED,
    SignatureOutcome.INVALID,
    SignatureOutcome.MISSING,
)


class CannotVerifyError(Exception):
    """A secret cannot be read, so the request is neither genuine nor forged."""


@dataclass(frozen=True)
class Verdict:
    outcome: SignatureOutcome
    # The current secret's row, if this rejection should be noted there.
    note_on: uuid.UUID | None


def _outcome(
    secret: EndpointVerificationSecret,
    cipher: SecretCipher | None,
    request: SignedRequest,
    now: datetime,
) -> SignatureOutcome | None:
    """None: cannot be told."""
    if cipher is None:
        return None
    context = encryption_context(secret.user_id, secret.endpoint_id, secret.id)
    try:
        verifier = get_verifier(SignatureProvider(secret.provider))
        plaintext = cipher.decrypt(EncryptedValue(secret.key_id, secret.ciphertext), context)
    except (ValueError, UndecryptableError):  # ValueError: a provider this version lacks
        return None
    return verifier.verify(request, SigningSecret(plaintext.decode()), now)


def best_outcome(
    secrets: Sequence[EndpointVerificationSecret],
    cipher: SecretCipher | None,
    request: SignedRequest,
    now: datetime,
) -> SignatureOutcome:
    """Any valid secret that verifies the request is enough. Fails closed: raises
    ``CannotVerifyError`` if none does and one could not be tried."""
    valid = [s for s in secrets if s.expires_at is None or s.expires_at > now]
    outcomes = {_outcome(secret, cipher, request, now) for secret in valid}
    if SignatureOutcome.VERIFIED in outcomes:
        return SignatureOutcome.VERIFIED
    if None in outcomes or not outcomes:
        raise CannotVerifyError
    return next(outcome for outcome in _BEST_FIRST if outcome in outcomes)


class CaptureVerifier:
    def __init__(self, session: AsyncSession, cipher: SecretCipher | None) -> None:
        self._session = session
        self._cipher = cipher

    async def check(
        self,
        tenant: TenantContext,
        endpoint_id: uuid.UUID,
        request: SignedRequest,
        received_at: datetime,
    ) -> Verdict | None:
        """None: the endpoint does not check signatures. Call with the endpoint locked: a change
        of its secrets that committed first is then seen."""
        secrets = await VerificationSecretRepository(self._session, tenant).list_for(endpoint_id)
        if not secrets:
            return None
        try:
            # Decrypting and hashing up to 1 MiB: off the event loop.
            outcome = await asyncio.to_thread(
                best_outcome, secrets, self._cipher, request, received_at
            )
        except CannotVerifyError:
            logger.error(
                "verification_unavailable",
                extra={
                    "endpoint_id": str(endpoint_id),
                    "encryption_key_ids": sorted({s.key_id for s in secrets}),
                },
            )
            raise
        if outcome.accepted:
            return Verdict(outcome, None)
        current = next((s for s in secrets if s.expires_at is None), None)
        due = current is not None and (
            current.last_rejected_at is None
            or current.last_rejected_at <= received_at - REJECTION_NOTE_INTERVAL
        )
        return Verdict(outcome, current.id if current is not None and due else None)

    async def note_rejection(
        self, tenant: TenantContext, verdict: Verdict, received_at: datetime
    ) -> None:
        """In a transaction of its own, after the capture's has ended. Only information for the
        owner: if it fails, the request is rejected all the same."""
        if verdict.note_on is None:
            return
        try:
            await self._session.execute(text(f"SET LOCAL lock_timeout = {NOTE_LOCK_TIMEOUT_MS}"))
            await VerificationSecretRepository(self._session, tenant).note_rejection(
                verdict.note_on, verdict.outcome, received_at, REJECTION_NOTE_INTERVAL
            )
            await self._session.commit()
        except SQLAlchemyError:  # also when no connection is free
            await self._session.rollback()
            logger.warning("rejection_not_noted", exc_info=True)
