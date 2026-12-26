"""Outbox claims for the dispatcher (T025, ADR-024).

``OutboxClaimer`` is a named system-process class (ADR-017 category 3): it claims due records
across tenants by lease and touches nothing but outbox rows, so it needs no tenant context.
It is allowlisted in the tenant code guard.

All times come from the database clock (``statement_timestamp()``), so dispatchers on
different hosts agree on leases. Every write after the claim is conditional on the claim
token, so a dispatcher whose lease expired cannot overwrite the claim that replaced it.
Callers own the transaction (commit after each call).
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast

from sqlalchemy import CursorResult, Update, func, select, update
from sqlalchemy.orm import Session

from app.modules.outbox.models import OutboxRecord

ERROR_TYPE_MAX_LENGTH = 100
_NOW = func.statement_timestamp()


@dataclass(frozen=True)
class ClaimedRecord:
    id: uuid.UUID
    event_id: uuid.UUID
    publish_attempts: int


class OutboxClaimer:
    """System process: claims and settles outbox records for publishing."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def claim(self, token: uuid.UUID, limit: int, lease: timedelta) -> list[ClaimedRecord]:
        """Lease up to ``limit`` due, unpublished records, oldest ``available_at`` first.

        Rows locked by a concurrent claimer are skipped, so parallel dispatchers get
        disjoint batches. A claimed record becomes due again when the lease ends.
        """
        due = (
            select(OutboxRecord.id, OutboxRecord.available_at)
            .where(OutboxRecord.published_at.is_(None), OutboxRecord.available_at <= _NOW)
            .order_by(OutboxRecord.available_at, OutboxRecord.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
            .cte("due")
        )
        statement = (
            update(OutboxRecord)
            .where(OutboxRecord.id == due.c.id)
            .values(available_at=_NOW + lease, claim_token=token)
            .returning(
                OutboxRecord.id,
                OutboxRecord.event_id,
                OutboxRecord.publish_attempts,
                due.c.available_at,
            )
        )
        rows = self._session.execute(statement).all()
        ordered: list[tuple[datetime, uuid.UUID, ClaimedRecord]] = [
            (row[3], row.id, ClaimedRecord(row.id, row.event_id, row.publish_attempts))
            for row in rows
        ]
        return [record for *_, record in sorted(ordered)]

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
