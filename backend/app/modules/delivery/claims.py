"""Atomic delivery claims (T030, ADR-025).

``DeliveryClaimer`` is a named system-process class (ADR-017 category 3), allowlisted in the
tenant code guard. A task message is only a hint: it names an event, and everything else
(tenant, endpoint, state) is read from PostgreSQL. The worker and the sweeper (T035) must
both use this claim, so there is one path into ``processing`` (ADR-006).

A claim commits before any work starts and counts as an attempt even if the worker then
crashes, so an event that kills its workers ends up ``dead`` instead of looping. Every later
write matches the claim token and generation, so a worker whose lease was taken over changes
nothing. Each claim and its outcome also update the attempt history (ADR-028). Times come
from the database clock. Callers own the transaction.
"""

import uuid
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from typing import Any, cast

from sqlalchemy import (
    ColumnElement,
    CursorResult,
    Row,
    Text,
    and_,
    func,
    literal,
    or_,
    select,
    update,
)
from sqlalchemy import cast as cast_type
from sqlalchemy.orm import Session

from app.common.encryption import EncryptedValue
from app.db.tenancy import TenantContext
from app.modules.auth.models import User
from app.modules.delivery.attempts import AttemptRecorder
from app.modules.delivery.forwarding import (
    WORKER_LOST_ERROR,
    AttemptResult,
    OutboundWebhook,
    StoredSigningSecret,
    forwarded_headers,
    is_own_delivery,
)
from app.modules.delivery.retries import host_busy_delay
from app.modules.endpoints.models import WebhookEndpoint
from app.modules.events.models import EventStatus, WebhookEvent, has_status
from app.modules.events.states import TERMINAL_STATUSES, ensure_transition
from app.modules.signing.models import EndpointSigningSecret
from app.modules.signing.secrets import encryption_context

_NOW = func.statement_timestamp()
_NO_EVENT = uuid.UUID(int=0)
# First key of the advisory lock per tenant; the second is a hash of the tenant's ID.
TENANT_LOCK_CLASS = 7_044
# The same per destination host. Always taken after the tenant's, so claims cannot deadlock.
HOST_LOCK_CLASS = 7_045
# The host of a stored URL, without the port: normalised on save (destinations.py).
_HOST_PATTERN = r"^https://(\[[^]]*\]|[^/:?]+)"


def _destination_host() -> ColumnElement[str]:
    return func.substring(WebhookEndpoint.destination_url, literal(_HOST_PATTERN, Text), type_=Text)


@dataclass(frozen=True)
class DeliveryClaim:
    """Exclusive right to make one delivery attempt until the lease ends."""

    event_id: uuid.UUID
    tenant: TenantContext
    generation: int
    attempt_number: int
    token: uuid.UUID
    max_attempts: int
    signing_secrets: tuple[StoredSigningSecret, ...] = ()  # empty: the endpoint does not sign


class ClaimRefusal(StrEnum):
    """Why no attempt may start now. Values are logged."""

    UNAVAILABLE = "unavailable"  # no such event, or another worker is claiming it right now
    TERMINAL = "terminal"
    LEASED = "leased"
    NOT_DUE = "not_due"
    PAUSED = "paused"
    ACCOUNT_INACTIVE = "account_inactive"  # held until the account is reactivated
    TENANT_BUSY = "tenant_busy"  # the tenant has its limit of deliveries in progress (ADR-029)
    HOST_BUSY = "host_busy"  # this call put it off: the host has its limit (ADR-033)
    CANCELLED = "cancelled"  # this call cancelled it: the endpoint is deleted
    EXHAUSTED = "exhausted"  # this call marked it dead: every attempt is used up


class DeliveryClaimer:
    """System process: claims one event for a delivery attempt, and settles it."""

    def __init__(self, session: Session) -> None:
        self._session = session
        self._attempts = AttemptRecorder(session)

    def claim(
        self,
        event_id: uuid.UUID,
        token: uuid.UUID,
        lease: timedelta,
        tenant_limit: int,
        host_limit: int,
    ) -> DeliveryClaim | ClaimRefusal:
        """Start the next attempt, or say why not. Commit in every case: a refusal may have
        cancelled the event, put it off or marked it dead."""
        # Before the endpoint's state: a delete removes the secrets with the endpoint, and one
        # that commits in between must be seen below, not turn into an unsigned delivery.
        signing_secrets = self._signing_secrets(event_id)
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
            self._move(event_id, status, EventStatus.CANCELLED, **self._abandon(event_id, row))
            return ClaimRefusal.CANCELLED
        if not row.is_active:
            return ClaimRefusal.ACCOUNT_INACTIVE
        if row.paused_at is not None:
            return ClaimRefusal.PAUSED
        if row.scheduled_later:
            return ClaimRefusal.NOT_DUE
        if row.attempt_count >= row.max_attempts:
            self._move(event_id, status, EventStatus.DEAD, **self._abandon(event_id, row))
            return ClaimRefusal.EXHAUSTED
        # Normally the dispatcher has seen to this (ADR-029). It cannot when messages wait in the
        # queue for long, or an endpoint is resumed while many of its messages are there.
        if self._in_progress(row.user_id) >= tenant_limit:
            return ClaimRefusal.TENANT_BUSY
        if self._in_progress_to(row.destination_host) >= host_limit:
            # Put off, not only refused: the message is used up, and the sweeper would wait
            # minutes before it took it for lost.
            self._move(
                event_id,
                status,
                EventStatus.RETRY_SCHEDULED,
                next_attempt_at=_NOW + host_busy_delay(),
                **self._abandon(event_id, row),
            )
            return ClaimRefusal.HOST_BUSY

        attempt_number = row.attempt_count + 1
        self._move(
            event_id,
            status,
            EventStatus.PROCESSING,
            attempt_count=attempt_number,
            claim_token=token,
            lease_expires_at=_NOW + lease,
            **self._abandon(event_id, row),
        )
        if not self._attempts.start(event_id):
            raise RuntimeError("this attempt number already has an outcome")
        return DeliveryClaim(
            event_id=event_id,
            tenant=TenantContext(tenant_id=row.user_id),
            generation=row.current_generation,
            attempt_number=attempt_number,
            token=token,
            max_attempts=row.max_attempts,
            signing_secrets=signing_secrets,
        )

    def load_request(self, claim: DeliveryClaim) -> OutboundWebhook:
        """What to send. Call it in the claim's own transaction."""
        row = self._payload(claim.event_id, claim.tenant.tenant_id)
        if row is None:  # pragma: no cover - the claim holds the row lock
            raise RuntimeError("claimed event not found")
        return OutboundWebhook(
            url=row.destination_url,
            query_string=row.query_string,
            headers=forwarded_headers(
                row.headers, claim.event_id, claim.generation, claim.attempt_number
            ),
            body=row.body,
            timeout_seconds=row.timeout_seconds,
            loops=is_own_delivery(row.headers),
            signing_secrets=claim.signing_secrets,
        )

    def settle(
        self, claim: DeliveryClaim, result: AttemptResult, retry_delay: timedelta | None
    ) -> EventStatus | None:
        """Record the outcome and move the event on: ``delivered``, ``retry_scheduled``, or
        ``dead`` after the last attempt, or at once if ``retry_delay`` is None. None, and no
        change, if the claim is lost."""
        values: dict[str, Any] = {"last_error": result.last_error}
        if result.error_type is None:
            new = EventStatus.DELIVERED
            values["delivered_at"] = _NOW
        elif retry_delay is None or claim.attempt_number >= claim.max_attempts:
            new = EventStatus.DEAD
        else:
            new = EventStatus.RETRY_SCHEDULED
            values["next_attempt_at"] = _NOW + retry_delay
        if not self._finish(claim, new, **values):
            return None
        self._attempts.finish(claim.event_id, claim.generation, claim.attempt_number, result)
        return new

    def release(self, claim: DeliveryClaim, error_type: str, retry_delay: timedelta) -> bool:
        """Undo a claim whose request was not sent, refunding the attempt, and try again after
        ``retry_delay``. False if the claim is lost.

        Never call this once a request may have been sent: the attempt must stay counted.
        """
        released = self._finish(
            claim,
            EventStatus.RETRY_SCHEDULED,
            attempt_count=WebhookEvent.attempt_count - 1,
            next_attempt_at=_NOW + retry_delay,
            last_error=error_type,
        )
        if released:
            self._attempts.mark_not_sent(
                claim.event_id, claim.generation, claim.attempt_number, error_type
            )
        return released

    def verify_access(self) -> None:
        """Run the claim's own statements against no row, raising if the login, the schema or
        a column grant is wrong (PostgreSQL checks privileges even when nothing matches)."""
        self._lock(_NO_EVENT)
        self._in_progress(_NO_EVENT)
        self._in_progress_to("")
        self._payload(_NO_EVENT, _NO_EVENT)
        self._signing_secrets(_NO_EVENT)
        self._move(
            _NO_EVENT,
            EventStatus.PROCESSING,
            EventStatus.PENDING,
            attempt_count=0,
            delivered_at=None,
            last_error=None,
        )
        self._attempts.start(_NO_EVENT)
        self._attempts.finish(_NO_EVENT, 1, 1, AttemptResult(duration_ms=0))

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
                _destination_host().label("destination_host"),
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

    def _in_progress(self, tenant_id: uuid.UUID) -> int:
        """Deliveries the tenant has running. Claims for one tenant take turns from here until
        the transaction ends, or two could take its last place together."""
        lock = func.pg_advisory_xact_lock(
            TENANT_LOCK_CLASS, func.hashtext(cast_type(tenant_id, Text))
        )
        self._session.execute(select(lock))  # its own statement: the count must see new claims
        running = select(func.count(WebhookEvent.id)).where(
            has_status(EventStatus.PROCESSING),
            WebhookEvent.lease_expires_at > _NOW,
            WebhookEvent.user_id == tenant_id,
        )
        return self._session.execute(running).scalar_one()

    def _in_progress_to(self, host: str) -> int:
        """Deliveries running to ``host``, for all tenants. Claims for one host take turns. A
        destination changed during a delivery counts under its new host."""
        lock = func.pg_advisory_xact_lock(HOST_LOCK_CLASS, func.hashtext(host))
        self._session.execute(select(lock))  # its own statement: the count must see new claims
        running = (
            select(func.count(WebhookEvent.id))
            .join(
                WebhookEndpoint,
                and_(
                    WebhookEndpoint.id == WebhookEvent.endpoint_id,
                    WebhookEndpoint.user_id == WebhookEvent.user_id,
                ),
            )
            .where(
                has_status(EventStatus.PROCESSING),
                WebhookEvent.lease_expires_at > _NOW,
                _destination_host() == host,
            )
        )
        return self._session.execute(running).scalar_one()

    def _payload(self, event_id: uuid.UUID, tenant_id: uuid.UUID) -> Row[Any] | None:
        statement = (
            select(
                WebhookEvent.query_string,
                WebhookEvent.headers,
                WebhookEvent.body,
                WebhookEndpoint.destination_url,
                WebhookEndpoint.timeout_seconds,
            )
            .join(
                WebhookEndpoint,
                and_(
                    WebhookEndpoint.id == WebhookEvent.endpoint_id,
                    WebhookEndpoint.user_id == WebhookEvent.user_id,
                ),
            )
            .where(WebhookEvent.id == event_id, WebhookEvent.user_id == tenant_id)
        )
        return self._session.execute(statement).one_or_none()

    def _signing_secrets(self, event_id: uuid.UUID) -> tuple[StoredSigningSecret, ...]:
        """The secrets to sign the event with now, the current one first."""
        statement = (
            select(
                EndpointSigningSecret.id,
                EndpointSigningSecret.user_id,
                EndpointSigningSecret.endpoint_id,
                EndpointSigningSecret.key_id,
                EndpointSigningSecret.ciphertext,
            )
            .join(
                WebhookEvent,
                and_(
                    WebhookEvent.endpoint_id == EndpointSigningSecret.endpoint_id,
                    WebhookEvent.user_id == EndpointSigningSecret.user_id,
                ),
            )
            .where(
                WebhookEvent.id == event_id,
                or_(
                    EndpointSigningSecret.expires_at.is_(None),
                    EndpointSigningSecret.expires_at > _NOW,
                ),
            )
            .order_by(EndpointSigningSecret.expires_at.desc().nulls_first())
        )
        return tuple(
            StoredSigningSecret(
                EncryptedValue(row.key_id, row.ciphertext),
                encryption_context(row.user_id, row.endpoint_id, row.id),
            )
            for row in self._session.execute(statement)
        )

    def _abandon(self, event_id: uuid.UUID, row: Row[Any]) -> dict[str, Any]:
        """Close the attempt of a worker whose lease ran out; the event columns to set."""
        if row.status != EventStatus.PROCESSING:
            return {}
        self._attempts.mark_lost(event_id, row.current_generation, row.attempt_count)
        return {"last_error": WORKER_LOST_ERROR}

    def _finish(self, claim: DeliveryClaim, new: EventStatus, **values: Any) -> bool:
        """End a claim that this worker still holds. False, and no change, if it is lost."""
        ensure_transition(EventStatus.PROCESSING, new)
        statement = (
            update(WebhookEvent)
            .where(
                WebhookEvent.id == claim.event_id,
                # Only a processing event holds a token (ck_webhook_events_claim_iff_processing).
                WebhookEvent.claim_token == claim.token,
                WebhookEvent.current_generation == claim.generation,
            )
            .values(status=new, claim_token=None, lease_expires_at=None, **values)
        )
        return cast(CursorResult[Any], self._session.execute(statement)).rowcount == 1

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
