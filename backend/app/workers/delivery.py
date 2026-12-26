"""What the worker does with one event ID (T030, ADR-025).

Nothing is sent yet: T032 connects the outbound transport here. Until then a claimed event is
released at once: it stays ``pending`` and its attempt is refunded. Nothing is ever reported
as delivered.
"""

import logging
import uuid
from collections.abc import Callable
from datetime import timedelta
from functools import cache

from sqlalchemy.exc import ProgrammingError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.common.config import Settings
from app.db.engine import create_sync_db_engine
from app.modules.delivery.claims import ClaimRefusal, DeliveryClaim, DeliveryClaimer

logger = logging.getLogger(__name__)

# Longer than the task hard time limit (120 s), so a claim never expires under a running task.
DELIVERY_LEASE = timedelta(seconds=180)

SessionFactory = Callable[[], Session]


def lazy_sessions(settings: Settings) -> SessionFactory:
    """Sessions on an engine created at first use.

    Celery's prefork parent builds the app and never runs a task, so each child process gets
    its own engine; a connection pool must not be shared across a fork.
    """
    if settings.database_url is None:
        raise ValueError("DATABASE_URL is not configured")

    @cache
    def factory() -> sessionmaker[Session]:
        return sessionmaker(create_sync_db_engine(settings), expire_on_commit=False)

    return lambda: factory()()


def check_database(settings: Settings) -> None:
    """Refuse to start a worker that cannot claim (connected to Celery's ``worker_init``).

    A wrong password or a missing grant never heals by itself, and the worker would consume
    every message without delivering it. Uses its own engine: this runs in the prefork parent.
    SystemExit, because Celery logs and ignores ordinary exceptions from signal receivers.
    """
    engine = create_sync_db_engine(settings)
    try:
        with Session(engine) as session:
            DeliveryClaimer(session).verify_access()
            session.rollback()
    except SQLAlchemyError as exc:
        logger.error("worker_database_check_failed", extra=_error(exc))
        raise SystemExit(1) from None
    finally:
        engine.dispose()


class DeliveryProcessor:
    def __init__(self, sessions: SessionFactory) -> None:
        self._sessions = sessions

    def __call__(self, event_id: uuid.UUID) -> None:
        """Never raises on database errors: the message is only a hint, and the event keeps
        its state in PostgreSQL for the sweeper (T035)."""
        try:
            with self._sessions() as session:
                result = DeliveryClaimer(session).claim(event_id, uuid.uuid4(), DELIVERY_LEASE)
                session.commit()
        except SQLAlchemyError as exc:
            _log_failure("delivery_claim_failed", exc, {"event_id": str(event_id)})
            return
        if isinstance(result, ClaimRefusal):
            logger.info(
                "delivery_not_claimed", extra={"event_id": str(event_id), "reason": result.value}
            )
            return
        logger.info("delivery_claimed", extra=_ids(result))
        try:
            with self._sessions() as session:
                released = DeliveryClaimer(session).release(result)
                session.commit()
        except SQLAlchemyError as exc:  # still claimed: the lease has to run out
            _log_failure("delivery_release_failed", exc, _ids(result))
            return
        if released:
            logger.info("delivery_released", extra=_ids(result))
        else:
            logger.warning("delivery_claim_lost", extra=_ids(result))


def _error(exc: SQLAlchemyError) -> dict[str, str | int]:
    """Type and SQLSTATE only: messages can carry connection details or row values."""
    sqlstate = getattr(getattr(exc, "orig", None), "sqlstate", None)
    return {"error_type": type(exc).__name__, "sqlstate": sqlstate or "none"}


def _log_failure(event: str, exc: SQLAlchemyError, ids: dict[str, str | int]) -> None:
    # A missing grant or column (ProgrammingError) does not heal by itself, unlike an outage.
    level = logging.ERROR if isinstance(exc, ProgrammingError) else logging.WARNING
    logger.log(level, event, extra={**ids, **_error(exc)})


def _ids(claim: DeliveryClaim) -> dict[str, str | int]:
    return {
        "event_id": str(claim.event_id),
        "generation": claim.generation,
        "attempt_number": claim.attempt_number,
    }
