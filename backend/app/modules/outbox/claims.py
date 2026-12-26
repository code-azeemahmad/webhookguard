"""Outbox claims for the dispatcher (T025, ADR-024), with a limit per tenant (ADR-029).

``OutboxClaimer`` is a named system-process class (ADR-017 category 3): it claims due records
across tenants by lease, so it needs no tenant context. It changes nothing but outbox rows, and
reads event state only to count each tenant's deliveries in progress. It is allowlisted in the
tenant code guard.

All times come from the database clock (``statement_timestamp()``), so dispatchers on
different hosts agree on leases. Every write after the claim is conditional on the claim
token, so a dispatcher whose lease expired cannot overwrite the claim that replaced it.
Callers own the transaction (commit after each call).
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, cast

from sqlalchemy import (
    CTE,
    CursorResult,
    Select,
    Update,
    and_,
    any_,
    func,
    literal_column,
    or_,
    select,
    true,
    tuple_,
    union,
    update,
)
from sqlalchemy.orm import Session
from sqlalchemy.sql.selectable import LateralFromClause

from app.modules.auth.models import User
from app.modules.endpoints.models import WebhookEndpoint
from app.modules.events.models import EventStatus, WebhookEvent, has_status
from app.modules.outbox.models import OutboxRecord

ERROR_TYPE_MAX_LENGTH = 100
# How long a sent message counts as a delivery in progress while no worker has claimed its event.
# After that it no longer holds the tenant's place: it may be lost, or have been turned away. If it
# is only late, the worker's own check keeps the limit (DeliveryClaimer).
QUEUED_FOR = timedelta(minutes=1)
# Arbitrary, but unique among this application's advisory locks (see recovery.py).
CLAIM_LOCK_ID = 7_044_001
_NOW = func.statement_timestamp()
_WAITING = OutboxRecord.published_at.is_(None)
# The order of ix_outbox_waiting_by_tenant.
_BY_TENANT = (OutboxRecord.user_id, OutboxRecord.available_at, OutboxRecord.id)


@dataclass(frozen=True)
class ClaimedRecord:
    id: uuid.UUID
    event_id: uuid.UUID
    publish_attempts: int


class OutboxClaimer:
    """System process: claims and settles outbox records for publishing."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def claim(
        self, token: uuid.UUID, limit: int, lease: timedelta, tenant_limit: int
    ) -> list[ClaimedRecord]:
        """Lease up to ``limit`` due, unpublished records, but no more per tenant than bring it
        to ``tenant_limit`` deliveries in progress. The rest stay due.

        Tenants take turns, each with its oldest ``available_at`` first. A claimed record
        becomes due again when the lease ends. Claimers wait for each other until the
        transaction ends: two that counted at the same time could exceed the limit together.
        """
        # A statement of its own, so that the next one sees what the previous claimer did.
        self._session.execute(select(func.pg_advisory_xact_lock(CLAIM_LOCK_ID)))
        rows = self._session.execute(self.statement(token, limit, lease, tenant_limit))
        return [ClaimedRecord(row.id, row.event_id, row.publish_attempts) for row in rows]

    @classmethod
    def statement(
        cls, token: uuid.UUID, limit: int, lease: timedelta, tenant_limit: int
    ) -> Select[Any]:
        due = cls._due(limit, tenant_limit)
        claimed = (
            update(OutboxRecord)
            .where(
                # An array, not a join: PostgreSQL overestimates ``due`` when a tenant has a long
                # backlog, and would read the whole table to join it.
                OutboxRecord.id == any_(func.array(select(due.c.id).scalar_subquery())),
                # Checked again on the locked row: a dispatcher whose lease ran out may be
                # marking it published right now.
                _WAITING,
                OutboxRecord.available_at <= _NOW,
            )
            .values(available_at=_NOW + lease, claim_token=token)
            .returning(OutboxRecord.id, OutboxRecord.event_id, OutboxRecord.publish_attempts)
            .cte("claimed")
        )
        return (
            select(claimed.c.id, claimed.c.event_id, claimed.c.publish_attempts)
            .join(due, due.c.id == claimed.c.id)
            .order_by(due.c.turn, due.c.available_at, due.c.id)
        )

    def has_due(self) -> bool:
        """Whether due records remain. After a claim that was not full: held by the limit."""
        due = select(OutboxRecord.id).where(_WAITING, OutboxRecord.available_at <= _NOW)
        return bool(self._session.execute(select(due.exists())).scalar_one())

    @classmethod
    def _due(cls, limit: int, tenant_limit: int) -> CTE:
        tenants = cls._waiting_tenants()
        in_progress = cls._in_progress(tenants)
        records = (
            select(
                OutboxRecord.id,
                OutboxRecord.available_at,
                func.row_number().over(order_by=_BY_TENANT).label("turn"),
            )
            .where(
                _WAITING,
                # "This tenant's due records", as one range of ix_outbox_waiting_by_tenant. With
                # ``user_id = ...``, PostgreSQL may choose the index on available_at alone and
                # read through every other tenant's backlog.
                tuple_(OutboxRecord.user_id, OutboxRecord.available_at).between(
                    tuple_(tenants.c.user_id, literal_column("'-infinity'::timestamptz")),
                    tuple_(tenants.c.user_id, _NOW),
                ),
            )
            .order_by(*_BY_TENANT)
            # Not the number of free places: PostgreSQL cannot plan for a limit it has to compute,
            # and would sort all of the tenant's records.
            .limit(tenant_limit)
            .correlate(tenants)
            .lateral("records")
        )
        return (
            select(records.c.id, records.c.available_at, records.c.turn)
            .select_from(tenants)
            .join(in_progress, true())
            .join(records, records.c.turn <= tenant_limit - in_progress.c.count)
            .order_by(records.c.turn, records.c.available_at, records.c.id)
            .limit(limit)
            .cte("due")
        )

    @staticmethod
    def _waiting_tenants() -> CTE:
        """Tenants with unpublished records, ending with a NULL that matches nothing.

        Steps from one tenant to the next in the index. DISTINCT would read every waiting
        record on every pass, however long one tenant's backlog is.
        """
        # In the whole order of that index: any index on user_id alone also covers the history.
        next_waiting = select(OutboxRecord.user_id).where(_WAITING).order_by(*_BY_TENANT).limit(1)
        tenants = select(next_waiting.scalar_subquery().label("user_id")).cte(
            "tenants", recursive=True
        )
        following = (
            next_waiting.where(OutboxRecord.user_id > tenants.c.user_id)
            .correlate(tenants)
            .scalar_subquery()
        )
        return tenants.union_all(select(following).where(tenants.c.user_id.is_not(None)))

    @staticmethod
    def _in_progress(tenants: CTE) -> LateralFromClause:
        """How many of the tenant's events a worker has, or is about to get."""
        user_id = tenants.c.user_id
        delivering = select(WebhookEvent.id).where(
            has_status(EventStatus.PROCESSING),
            WebhookEvent.lease_expires_at > _NOW,
            WebhookEvent.user_id == user_id,
        )
        being_sent = select(OutboxRecord.event_id).where(
            OutboxRecord.user_id == user_id,
            _WAITING,
            OutboxRecord.claim_token.is_not(None),
            OutboxRecord.available_at > _NOW,
        )
        # Sent, and not used up yet: no attempt has started since the event became due.
        due_since = func.coalesce(WebhookEvent.next_attempt_at, WebhookEvent.lease_expires_at)
        queued = (
            select(OutboxRecord.event_id)
            # By ID alone. The owner is the same (foreign key), and naming it here makes PostgreSQL
            # read all of the tenant's events instead of these few.
            .join(WebhookEvent, WebhookEvent.id == OutboxRecord.event_id)
            .join(
                WebhookEndpoint,
                and_(
                    WebhookEndpoint.id == WebhookEvent.endpoint_id,
                    WebhookEndpoint.user_id == WebhookEvent.user_id,
                ),
            )
            .join(User, User.id == OutboxRecord.user_id)
            .where(
                OutboxRecord.user_id == user_id,
                OutboxRecord.published_at >= _NOW - QUEUED_FOR,
                or_(
                    WebhookEvent.status == EventStatus.PENDING.value,
                    OutboxRecord.published_at >= due_since,
                ),
                # Workers turn held events away, which leaves no trace in the event.
                WebhookEndpoint.paused_at.is_(None),
                User.is_active,
            )
        )
        # UNION, not UNION ALL: an event may have several messages.
        events = union(
            delivering.correlate(tenants), being_sent.correlate(tenants), queued.correlate(tenants)
        ).subquery("events")
        return select(func.count().label("count")).select_from(events).lateral("in_progress")

    def mark_published(self, token: uuid.UUID, record_id: uuid.UUID) -> bool:
        statement = (
            self._claimed(token, [record_id])
            # created_at comes from the API's clock: never record publication before it.
            .values(published_at=func.greatest(_NOW, OutboxRecord.created_at), claim_token=None)
        )
        return self._rowcount(statement) == 1

    def record_failure(
        self, token: uuid.UUID, record_id: uuid.UUID, error_type: str, backoff: timedelta
    ) -> bool:
        statement = self._claimed(token, [record_id]).values(
            publish_attempts=OutboxRecord.publish_attempts + 1,
            last_publish_error=error_type[:ERROR_TYPE_MAX_LENGTH],
            claim_token=None,
            available_at=_NOW + backoff,
        )
        return self._rowcount(statement) == 1

    def release(self, token: uuid.UUID, record_ids: Sequence[uuid.UUID], delay: timedelta) -> int:
        """Give back records this claim did not attempt, due again after ``delay``."""
        if not record_ids:
            return 0
        statement = self._claimed(token, record_ids).values(
            claim_token=None, available_at=_NOW + delay
        )
        return self._rowcount(statement)

    @staticmethod
    def _claimed(token: uuid.UUID, record_ids: Sequence[uuid.UUID]) -> Update:
        return update(OutboxRecord).where(
            OutboxRecord.id.in_(record_ids),
            # A published record never holds a token (ck_outbox_published_not_claimed), so
            # matching the token also excludes published records.
            OutboxRecord.claim_token == token,
        )

    def _rowcount(self, statement: Update) -> int:
        result = cast(CursorResult[Any], self._session.execute(statement))
        return result.rowcount
