"""Atomic delivery claims (T030, ADR-025).

``DeliveryClaimer`` is a named system-process class (ADR-017 category 3), allowlisted in the
tenant code guard. A task message is only a hint: it names an event, and everything else
(tenant, endpoint, state) is read from PostgreSQL. The worker and the sweeper (T035) must
both use this claim, so there is one path into ``processing`` (ADR-006).

A claim commits before any work starts and counts as an attempt even if the worker then
crashes, so an event that kills its workers ends up ``dead`` instead of looping. Every later
write matches the claim token and generation, so a worker whose lease was taken over changes
nothing. Times come from the database clock. Callers own the transaction.
"""

import uuid
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from typing import Any, cast

from sqlalchemy import CursorResult, Row, and_, func, select, update
from sqlalchemy.orm import Session

from app.db.tenancy import TenantContext
from app.modules.auth.models import User
from app.modules.endpoints.models import WebhookEndpoint
from app.modules.events.models import EventStatus, WebhookEvent
from app.modules.events.states import TERMINAL_STATUSES, ensure_transition

_NOW = func.statement_timestamp()
_NO_EVENT = uuid.UUID(int=0)


@dataclass(frozen=True)
class DeliveryClaim:
    """Exclusive right to make one delivery attempt until the lease ends."""

    event_id: uuid.UUID
    tenant: TenantContext
    generation: int
    attempt_number: int
    token: uuid.UUID


class ClaimRefusal(StrEnum):
    """Why no attempt may start now. Values are logged."""

    UNAVAILABLE = "unavailable"  # no such event, or another worker is claiming it right now
    TERMINAL = "terminal"
    LEASED = "leased"
    NOT_DUE = "not_due"
    PAUSED = "paused"
    ACCOUNT_INACTIVE = "account_inactive"  # held until the account is reactivated
    CANCELLED = "cancelled"  # this call cancelled it: the endpoint is deleted
    EXHAUSTED = "exhausted"  # this call marked it dead: every attempt is used up


class DeliveryClaimer:
    """System process: claims one event for a delivery attempt."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def claim(
        self, event_id: uuid.UUID, token: uuid.UUID, lease: timedelta
    ) -> DeliveryClaim | ClaimRefusal:
        """Start the next attempt, or say why not. Commit in every case: a refusal may have
        cancelled the event or marked it dead."""
        row = self._lock(event_id)
        if row is None:
            return ClaimRefusal.UNAVAILABLE
        status = EventStatus(row.status)
        if status in TERMINAL_STATUSES:
            return ClaimRefusal.TERMINAL
        if row.lease_live:
            return ClaimRefusal.LEASED
        # Before paused: a deleted endpoint can never be resumed (ADR-018).
        if row.deleted_at is not None:
            self._move(event_id, status, EventStatus.CANCELLED)
            return ClaimRefusal.CANCELLED
        if not row.is_active:
            return ClaimRefusal.ACCOUNT_INACTIVE
        if row.paused_at is not None:
            return ClaimRefusal.PAUSED
        if row.scheduled_later:
            return ClaimRefusal.NOT_DUE
        if row.attempt_count >= row.max_attempts:
            self._move(event_id, status, EventStatus.DEAD)
            return ClaimRefusal.EXHAUSTED

        attempt_number = row.attempt_count + 1
        self._move(
            event_id,
            status,
            EventStatus.PROCESSING,
            attempt_count=attempt_number,
            claim_token=token,
            lease_expires_at=_NOW + lease,
        )
        return DeliveryClaim(
            event_id=event_id,
            tenant=TenantContext(tenant_id=row.user_id),
            generation=row.current_generation,
            attempt_number=attempt_number,
            token=token,
        )

    def release(self, claim: DeliveryClaim) -> bool:
        """Undo a claim whose attempt never started, refunding it. False if the claim is lost.

        Never call this once a request may have been sent: the attempt must stay counted.
        """
        ensure_transition(EventStatus.PROCESSING, EventStatus.PENDING)
        statement = (
            update(WebhookEvent)
            .where(
                WebhookEvent.id == claim.event_id,
                # Only a processing event holds a token (ck_webhook_events_claim_iff_processing).
                WebhookEvent.claim_token == claim.token,
                WebhookEvent.current_generation == claim.generation,
            )
            .values(
                status=EventStatus.PENDING,
                attempt_count=WebhookEvent.attempt_count - 1,
                claim_token=None,
                lease_expires_at=None,
            )
        )
        return cast(CursorResult[Any], self._session.execute(statement)).rowcount == 1

    def verify_access(self) -> None:
        """Run the claim's own statements against no row, raising if the login, the schema or
        a column grant is wrong (PostgreSQL checks privileges even when nothing matches)."""
        self._lock(_NO_EVENT)
        self._move(_NO_EVENT, EventStatus.PROCESSING, EventStatus.PENDING, attempt_count=0)

    def _lock(self, event_id: uuid.UUID) -> Row[Any] | None:
        """Lock the event row until the transaction ends; None if missing or locked.

        The endpoint and account are read without a lock. A pause, delete or deactivation
        that commits just after this read lets the attempt go ahead, like one already in flight
        (ADR-018).
        """
        statement = (
            select(
                WebhookEvent.user_id,
                WebhookEvent.status,
                WebhookEvent.current_generation,
                WebhookEvent.attempt_count,
                func.coalesce(WebhookEvent.lease_expires_at > _NOW, False).label("lease_live"),
                func.coalesce(WebhookEvent.next_attempt_at > _NOW, False).label("scheduled_later"),
                WebhookEndpoint.max_attempts,
                WebhookEndpoint.paused_at,
                WebhookEndpoint.deleted_at,
                User.is_active,
            )
            .join(
                WebhookEndpoint,
                and_(
                    WebhookEndpoint.id == WebhookEvent.endpoint_id,
                    WebhookEndpoint.user_id == WebhookEvent.user_id,
                ),
            )
            .join(User, User.id == WebhookEvent.user_id)
            .where(WebhookEvent.id == event_id)
            .with_for_update(of=WebhookEvent, key_share=True, skip_locked=True)
        )
        return cast(Row[Any] | None, self._session.execute(statement).one_or_none())

    def _move(
        self, event_id: uuid.UUID, current: EventStatus, new: EventStatus, **values: Any
    ) -> None:
        """Change the state of the row this transaction has locked, clearing claim and
        schedule unless ``values`` sets them."""
        ensure_transition(current, new)
        cleared = {"claim_token": None, "lease_expires_at": None, "next_attempt_at": None}
        self._session.execute(
            update(WebhookEvent)
            .where(WebhookEvent.id == event_id)
            .values(status=new, **{**cleared, **values})
        )
