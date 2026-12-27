"""Durable ingestion: event and outbox commit together before acknowledgement (ADR-020).

FR-05, FR-07, FR-09. The transaction is short: the request is read and bounded before it
begins, and no network call happens inside it.
"""

import asyncio
import logging
import math
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from http import HTTPStatus

from sqlalchemy import func, text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.clock import Clock, utc_now
from app.common.encryption import SecretCipher
from app.common.errors import AppError
from app.modules.endpoints.capture import CaptureTarget, CaptureTokenLookup
from app.modules.events.models import EventStatus, WebhookEvent
from app.modules.events.repository import EventRepository
from app.modules.ingestion.dedupe import dedupe_key
from app.modules.ingestion.request_capture import CapturedRequest
from app.modules.outbox.models import OutboxRecord
from app.modules.outbox.repository import OutboxRepository
from app.modules.security.signatures import SignedRequest
from app.modules.usage.repository import DailyUsageRepository, Usage, day_of, next_day
from app.modules.verification.check import CannotVerifyError, CaptureVerifier
from app.modules.verification.service import verification_unavailable

logger = logging.getLogger(__name__)

# Providers retry 5xx with backoff, so events sent during a short pause usually arrive later.
PAUSED_RETRY_AFTER_SECONDS = 60
# A capture waits at most this long behind an endpoint change, so a burst on one endpoint
# cannot hold pool connections for the whole statement timeout (ADR-020).
CAPTURE_LOCK_TIMEOUT_MS = 2000
BUSY_RETRY_AFTER_SECONDS = 5
LOCK_NOT_AVAILABLE = "55P03"
# The owner sees when a webhook was last refused, to the minute: a flood must not write each time.
REFUSAL_NOTE_INTERVAL = timedelta(minutes=1)
REFUSAL_NOTE_LOCK_TIMEOUT_MS = 500


def capture_not_found() -> AppError:
    """Unknown, malformed, deleted, and deactivated-owner tokens are indistinguishable."""
    return AppError("CAPTURE_NOT_FOUND", "Unknown capture URL.", HTTPStatus.NOT_FOUND)


def endpoint_paused() -> AppError:
    return AppError(
        "ENDPOINT_PAUSED",
        "This endpoint is paused and is not accepting events.",
        HTTPStatus.SERVICE_UNAVAILABLE,
        headers={"Retry-After": str(PAUSED_RETRY_AFTER_SECONDS)},
    )


def endpoint_busy() -> AppError:
    return AppError(
        "ENDPOINT_BUSY",
        "This endpoint is busy; retry shortly.",
        HTTPStatus.SERVICE_UNAVAILABLE,
        headers={"Retry-After": str(BUSY_RETRY_AFTER_SECONDS)},
    )


def daily_limit_reached(now: datetime) -> AppError:
    """Not RATE_LIMITED: trying again in a moment does not help."""
    wait = math.ceil((next_day(day_of(now)) - now).total_seconds())
    return AppError(
        "DAILY_LIMIT_REACHED",
        "The daily limit of this account is reached. Try again after midnight UTC.",
        HTTPStatus.TOO_MANY_REQUESTS,
        headers={"Retry-After": str(wait)},
    )


def signature_invalid() -> AppError:
    """Missing, wrong and expired signatures get the same answer; the owner sees which."""
    return AppError(
        "SIGNATURE_INVALID",
        "The request has no valid signature for this endpoint.",
        HTTPStatus.UNAUTHORIZED,
    )


def _is_lock_timeout(exc: DBAPIError) -> bool:
    return getattr(exc.orig, "sqlstate", None) == LOCK_NOT_AVAILABLE


@dataclass(frozen=True)
class IngestResult:
    event_id: uuid.UUID
    # True: same dedupe key as an earlier event on this endpoint; nothing new was stored.
    duplicate: bool


class IngestionService:
    def __init__(
        self, session: AsyncSession, cipher: SecretCipher | None = None, clock: Clock = utc_now
    ) -> None:
        self._session = session
        self._verifier = CaptureVerifier(session, cipher)
        self.clock = clock

    async def ingest(self, token: str, request: CapturedRequest) -> IngestResult:
        """Persist the event and its outbox record; return only after they commit.

        A duplicate (ADR-022) stores nothing and returns the original event's id.
        """
        # Constant, so not a bind parameter (SET does not accept them).
        await self._session.execute(text(f"SET LOCAL lock_timeout = {CAPTURE_LOCK_TIMEOUT_MS}"))
        async with self._busy_on_lock_timeout():
            target = await CaptureTokenLookup(self._session).lock_for_capture(token)
        if target is None or target.paused:
            # Release the lock and connection now, not at dependency teardown.
            await self._session.rollback()
            raise capture_not_found() if target is None else endpoint_paused()

        # Before duplicates: a forged request must not learn of an event, or claim its key.
        verified = await self._verified(target, request)

        now = self.clock()
        # JSON parsing (stripe strategy) takes ~60 ms per MiB: keep it off the event loop.
        dedupe = await asyncio.to_thread(
            dedupe_key, target.dedupe_strategy, target.dedupe_header, request, verified=verified
        )
        events = EventRepository(self._session, target.tenant)
        counter = DailyUsageRepository(self._session, target.tenant)
        # Looked at before anything is written, so that a flood beyond the limit costs little.
        # Captures at the same moment do not see each other: they can pass the limit by one for
        # each database connection (ADR-056).
        usage = await counter.on(day_of(now))
        if not usage.fits(request.stored_size):
            original = (
                None
                if dedupe.key is None
                else await events.find_by_dedupe_key(target.endpoint_id, dedupe.key)
            )
            if original is None:
                raise await self._over_limit(target, usage, now)
            await self._session.rollback()
            return IngestResult(event_id=original, duplicate=True)

        event = WebhookEvent(
            id=uuid.uuid4(),
            endpoint_id=target.endpoint_id,
            method=request.method,
            query_string=request.query_string,
            headers=[list(pair) for pair in request.headers],
            body=request.body,
            content_type=request.content_type,
            dedupe_key=dedupe.key,
            dedupe_outcome=dedupe.outcome,
            signature_verified=verified,
            status=EventStatus.PENDING,
            # Explicit: insert_unless_duplicate() copies attributes, so an unset default
            # would be inserted as NULL.
            current_generation=1,
            attempt_count=0,
            received_at=request.received_at,
            created_at=now,
        )
        # A concurrent capture with the same key waits here for the first one to finish.
        async with self._busy_on_lock_timeout():
            inserted = await events.insert_unless_duplicate(event)
        if not inserted:
            if dedupe.key is None:  # pragma: no cover - only keyed events can conflict
                raise RuntimeError("conflict on an event without a dedupe key")
            original = await events.find_by_dedupe_key(target.endpoint_id, dedupe.key)
            await self._session.rollback()
            if original is None:  # removed between the conflict and the lookup: retry later
                raise endpoint_busy()
            return IngestResult(event_id=original, duplicate=True)

        OutboxRepository(self._session, target.tenant).add(
            OutboxRecord(
                event_id=event.id,
                created_at=now,
                # The dispatcher compares available_at with the database clock, so it is
                # set from that clock too: API clock skew cannot delay dispatch.
                available_at=func.statement_timestamp(),
            )
        )
        await self._session.flush()
        # Last, because another capture that uses the same counter waits until the commit.
        async with self._busy_on_lock_timeout():
            await counter.count(day_of(now), request.stored_size)
        await self._session.commit()
        return IngestResult(event_id=event.id, duplicate=False)

    async def _over_limit(self, target: CaptureTarget, usage: Usage, now: datetime) -> AppError:
        await self._session.rollback()
        if usage.last_refused_at is None or now - usage.last_refused_at >= REFUSAL_NOTE_INTERVAL:
            await self._note_refusal(target, now)
        logger.info("daily_limit_reached", extra={"tenant_id": str(target.tenant.tenant_id)})
        return daily_limit_reached(now)

    async def _note_refusal(self, target: CaptureTarget, now: datetime) -> None:
        """Only information for the owner: if it fails, the webhook is refused all the same."""
        try:
            await self._session.execute(
                text(f"SET LOCAL lock_timeout = {REFUSAL_NOTE_LOCK_TIMEOUT_MS}")
            )
            await DailyUsageRepository(self._session, target.tenant).note_refusal(day_of(now), now)
            await self._session.commit()
        except SQLAlchemyError:  # also when no connection is free
            await self._session.rollback()
            logger.warning("refusal_not_noted", exc_info=True)

    async def _verified(self, target: CaptureTarget, request: CapturedRequest) -> bool:
        """True: the signature is valid. False: the endpoint does not check any. Raises, and ends
        the transaction, for everything else."""
        signed = SignedRequest(body=request.body, headers=request.headers)
        try:
            verdict = await self._verifier.check(
                target.tenant, target.endpoint_id, signed, request.received_at
            )
        except CannotVerifyError:
            await self._session.rollback()
            raise verification_unavailable() from None
        if verdict is None:
            return False
        if verdict.outcome.accepted:
            return True
        await self._session.rollback()
        await self._verifier.note_rejection(target.tenant, verdict, request.received_at)
        raise signature_invalid()

    @asynccontextmanager
    async def _busy_on_lock_timeout(self) -> AsyncIterator[None]:
        try:
            yield
        except DBAPIError as exc:
            if not _is_lock_timeout(exc):
                raise
            await self._session.rollback()
            raise endpoint_busy() from exc
