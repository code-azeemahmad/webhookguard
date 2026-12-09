"""Durable ingestion: event and outbox commit together before acknowledgement (ADR-020).

FR-05, FR-07, FR-09. The transaction is short: the request is read and bounded before it
begins, and no network call happens inside it.
"""

import uuid
from http import HTTPStatus

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.clock import Clock, utc_now
from app.common.errors import AppError
from app.modules.endpoints.capture import CaptureTokenLookup
from app.modules.events.models import EventStatus, WebhookEvent
from app.modules.events.repository import EventRepository
from app.modules.ingestion.request_capture import CapturedRequest
from app.modules.outbox.models import OutboxRecord
from app.modules.outbox.repository import OutboxRepository

# Providers retry 5xx with backoff, so events sent during a short pause usually arrive later.
PAUSED_RETRY_AFTER_SECONDS = 60
# A capture waits at most this long behind an endpoint change, so a burst on one endpoint
# cannot hold pool connections for the whole statement timeout (ADR-020).
CAPTURE_LOCK_TIMEOUT_MS = 2000
BUSY_RETRY_AFTER_SECONDS = 5
LOCK_NOT_AVAILABLE = "55P03"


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
        "This endpoint is being changed; retry shortly.",
        HTTPStatus.SERVICE_UNAVAILABLE,
        headers={"Retry-After": str(BUSY_RETRY_AFTER_SECONDS)},
    )


def _is_lock_timeout(exc: DBAPIError) -> bool:
    return getattr(exc.orig, "sqlstate", None) == LOCK_NOT_AVAILABLE


class IngestionService:
    def __init__(self, session: AsyncSession, clock: Clock = utc_now) -> None:
        self._session = session
        self.clock = clock

    async def ingest(self, token: str, request: CapturedRequest) -> uuid.UUID:
        """Persist the event and its outbox record; return only after they commit."""
        # Constant, so not a bind parameter (SET does not accept them).
        await self._session.execute(text(f"SET LOCAL lock_timeout = {CAPTURE_LOCK_TIMEOUT_MS}"))
        try:
            target = await CaptureTokenLookup(self._session).lock_for_capture(token)
        except DBAPIError as exc:
            if not _is_lock_timeout(exc):
                raise
            await self._session.rollback()
            raise endpoint_busy() from exc
        if target is None or target.paused:
            # Release the lock and connection now, not at dependency teardown.
            await self._session.rollback()
            raise capture_not_found() if target is None else endpoint_paused()

        now = self.clock()
        event = WebhookEvent(
            id=uuid.uuid4(),
            endpoint_id=target.endpoint_id,
            method=request.method,
            query_string=request.query_string,
            headers=[list(pair) for pair in request.headers],
            body=request.body,
            content_type=request.content_type,
            status=EventStatus.PENDING,
            received_at=request.received_at,
            created_at=now,
        )
        EventRepository(self._session, target.tenant).add(event)
        OutboxRepository(self._session, target.tenant).add(
            OutboxRecord(event_id=event.id, created_at=now)
        )
        await self._session.commit()
        return event.id
