"""Writes delivery attempt history (T032, ADR-028).

``AttemptRecorder`` is a named system-process class (ADR-017 category 3), allowlisted in the
tenant code guard. ``DeliveryClaimer`` uses it inside its own transactions, so an attempt and
the event state it belongs to always change together. Times come from the database clock.
"""

import uuid
from typing import Any, cast

from sqlalchemy import CursorResult, bindparam, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.modules.delivery.forwarding import WORKER_LOST_ERROR, AttemptResult
from app.modules.delivery.models import AttemptStatus, DeliveryAttempt
from app.modules.events.models import WebhookEvent

_NOW = func.statement_timestamp()


class AttemptRecorder:
    """System process: records the attempts of claimed events."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def start(self, event_id: uuid.UUID) -> bool:
        """Record the attempt that the event row now counts. False if there is no such event,
        or if that attempt already happened.

        Owner, generation and number are copied from the event row, never passed in. A number
        whose request was never sent is used again.
        """
        source = select(
            func.gen_random_uuid(),
            WebhookEvent.user_id,
            WebhookEvent.id,
            WebhookEvent.current_generation,
            WebhookEvent.attempt_count,
            bindparam(None, AttemptStatus.STARTED.value),
            _NOW,
        ).where(WebhookEvent.id == event_id)
        columns = (
            "id",
            "user_id",
            "event_id",
            "generation",
            "attempt_number",
            "status",
            "started_at",
        )
        statement = insert(DeliveryAttempt).from_select(columns, source, include_defaults=False)
        statement = statement.on_conflict_do_update(
            index_elements=["event_id", "generation", "attempt_number"],
            set_={
                "status": AttemptStatus.STARTED,
                "started_at": _NOW,
                "completed_at": None,
                "duration_ms": None,
                "error_type": None,
            },
            where=DeliveryAttempt.status == AttemptStatus.NOT_SENT,
        )
        # RETURNING, because the ORM reports no row count for INSERT ... SELECT.
        rows = self._session.execute(statement.returning(DeliveryAttempt.event_id)).all()
        return len(rows) == 1

    def finish(
        self, event_id: uuid.UUID, generation: int, attempt_number: int, result: AttemptResult
    ) -> bool:
        delivered = result.error_type is None
        headers = result.response_headers
        return self._complete(
            event_id,
            generation,
            attempt_number,
            AttemptStatus.SUCCEEDED if delivered else AttemptStatus.FAILED,
            http_status_code=result.http_status_code,
            duration_ms=result.duration_ms,
            response_headers=None if headers is None else [list(pair) for pair in headers],
            response_body_excerpt=result.response_body_excerpt,
            error_type=result.error_type,
        )

    def mark_lost(self, event_id: uuid.UUID, generation: int, attempt_number: int) -> bool:
        """The worker stopped before it recorded an outcome."""
        return self._complete(
            event_id, generation, attempt_number, AttemptStatus.LOST, error_type=WORKER_LOST_ERROR
        )

    def mark_not_sent(
        self, event_id: uuid.UUID, generation: int, attempt_number: int, error_type: str
    ) -> bool:
        return self._complete(
            event_id, generation, attempt_number, AttemptStatus.NOT_SENT, error_type=error_type
        )

    def _complete(
        self,
        event_id: uuid.UUID,
        generation: int,
        attempt_number: int,
        status: AttemptStatus,
        **values: Any,
    ) -> bool:
        statement = (
            update(DeliveryAttempt)
            .where(
                DeliveryAttempt.event_id == event_id,
                DeliveryAttempt.generation == generation,
                DeliveryAttempt.attempt_number == attempt_number,
                DeliveryAttempt.status == AttemptStatus.STARTED,  # an outcome is final
            )
            .values(status=status, completed_at=_NOW, **values)
        )
        return cast(CursorResult[Any], self._session.execute(statement)).rowcount == 1
