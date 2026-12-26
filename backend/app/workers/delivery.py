"""What the worker does with one event ID (T030, T032, ADR-025, ADR-028).

Claim and load the event in one transaction, send it with no transaction open, then record the
outcome in another. If the worker stops in between, the lease runs out and the event is sent
again: delivery is at-least-once.
"""

import logging
import time
import uuid
from collections.abc import Callable
from datetime import timedelta
from functools import cache

from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.common.config import Settings
from app.common.encryption import SecretCipher, UndecryptableError
from app.db.engine import create_sync_db_engine
from app.modules.delivery.claims import ClaimRefusal, DeliveryClaim, DeliveryClaimer
from app.modules.delivery.forwarding import (
    LOOP_ERROR,
    SIGNING_ERROR,
    AttemptResult,
    Headers,
    OutboundWebhook,
    failure_result,
    response_result,
)
from app.modules.delivery.retries import retry_delay
from app.modules.delivery.transport import FailureKind, OutboundError, OutboundTransport
from app.modules.events.models import EventStatus
from app.modules.signing.signatures import signature_headers
from app.workers.process import db_error_level, describe_db_error

logger = logging.getLogger(__name__)

# Longer than the task hard time limit (120 s), so a claim never expires under a running task.
DELIVERY_LEASE = timedelta(seconds=180)

# After an outage of our own proxy, or while a signing secret cannot be decrypted. The attempt
# is refunded, so there is nothing to count up.
NOT_SENT_RETRY_DELAY = timedelta(minutes=5)

# Waits before saving a known outcome again. Losing it means a duplicate delivery, or a dead
# event that was in fact delivered.
SETTLE_RETRY_SECONDS = (1.0, 3.0)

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
        logger.error("worker_database_check_failed", extra=describe_db_error(exc))
        raise SystemExit(1) from None
    finally:
        engine.dispose()


class DeliveryProcessor:
    def __init__(
        self,
        sessions: SessionFactory,
        transport: OutboundTransport,
        tenant_limit: int,
        host_limit: int,
        cipher: SecretCipher | None = None,
    ) -> None:
        self._sessions = sessions
        self._transport = transport
        self._tenant_limit = tenant_limit
        self._host_limit = host_limit
        self._cipher = cipher

    def __call__(self, event_id: uuid.UUID) -> None:
        """Never raises on database errors: the message is only a hint, and the event keeps
        its state in PostgreSQL for the sweeper (T035)."""
        started = self._claim(event_id)
        if started is None:
            return
        claim, webhook = started
        if webhook.loops:
            self._settle(claim, AttemptResult(duration_ms=0, error_type=LOOP_ERROR))
            return
        try:
            signature = self._signature(claim, webhook)
        except UndecryptableError:
            # Never send it unsigned: the receiver relies on signatures.
            self._release(claim, SIGNING_ERROR)
            return
        begun = time.monotonic()
        try:
            response = self._transport.send(
                webhook.url,
                (*webhook.headers, *signature),
                webhook.body,
                webhook.timeout_seconds,
                webhook.query_string,
            )
            result = response_result(response, _elapsed_ms(begun))
        except OutboundError as exc:
            if exc.kind is FailureKind.PROXY_UNAVAILABLE:
                self._release(claim, exc.kind.value)
                return
            result = failure_result(exc.kind, _elapsed_ms(begun))
        except SoftTimeLimitExceeded:
            # The transport's own deadline comes far earlier, so something stalled.
            result = failure_result(FailureKind.TIMEOUT, _elapsed_ms(begun))
        self._settle(claim, result)

    def _signature(self, claim: DeliveryClaim, webhook: OutboundWebhook) -> Headers:
        """Signature headers for this attempt; none if the endpoint does not sign."""
        if not webhook.signing_secrets:
            return ()
        if self._cipher is None:
            raise UndecryptableError
        keys = [self._cipher.decrypt(s.value, s.context) for s in webhook.signing_secrets]
        return signature_headers(keys, str(claim.event_id), int(time.time()), webhook.body)

    def _claim(self, event_id: uuid.UUID) -> tuple[DeliveryClaim, OutboundWebhook] | None:
        try:
            with self._sessions() as session:
                claimer = DeliveryClaimer(session)
                claim = claimer.claim(
                    event_id, uuid.uuid4(), DELIVERY_LEASE, self._tenant_limit, self._host_limit
                )
                webhook = claimer.load_request(claim) if isinstance(claim, DeliveryClaim) else None
                session.commit()
        except SQLAlchemyError as exc:
            _log_failure("delivery_claim_failed", exc, {"event_id": str(event_id)})
            return None
        if isinstance(claim, ClaimRefusal) or webhook is None:
            logger.info(
                "delivery_not_claimed", extra={"event_id": str(event_id), "reason": str(claim)}
            )
            return None
        logger.info("delivery_claimed", extra=_ids(claim))
        return claim, webhook

    def _settle(self, claim: DeliveryClaim, result: AttemptResult) -> None:
        delay = None
        if result.error_type is not None:
            delay = retry_delay(
                result.error_type, result.http_status_code, result.retry_after, claim.attempt_number
            )
        # If every try fails the event stays claimed, and the lease has to run out.
        for wait in (*SETTLE_RETRY_SECONDS, None):
            try:
                with self._sessions() as session:
                    status = DeliveryClaimer(session).settle(claim, result, delay)
                    session.commit()
                break
            except SQLAlchemyError as exc:
                _log_failure("delivery_settle_failed", exc, _ids(claim))
                if wait is None:
                    return
                time.sleep(wait)
            except SoftTimeLimitExceeded:
                logger.error("delivery_settle_interrupted", extra=_ids(claim))
                return
        if status is None:  # or an earlier try was saved and only its reply was lost
            logger.warning("delivery_claim_lost", extra=_ids(claim))
            return
        outcome = {
            "status": status.value,
            "error": result.last_error or "none",
            "duration_ms": result.duration_ms,
        }
        if status is EventStatus.RETRY_SCHEDULED and delay is not None:
            outcome["retry_in_seconds"] = round(delay.total_seconds())
        # A permanent failure loses the event: many at once may be our own egress policy's fault.
        given_up = result.error_type is not None and delay is None
        level = logging.WARNING if given_up else logging.INFO
        logger.log(level, "delivery_attempt_finished", extra={**_ids(claim), **outcome})

    def _release(self, claim: DeliveryClaim, error_type: str) -> None:
        """Nothing was sent, and it was our fault: the customer keeps the attempt."""
        try:
            with self._sessions() as session:
                released = DeliveryClaimer(session).release(claim, error_type, NOT_SENT_RETRY_DELAY)
                session.commit()
        except SQLAlchemyError as exc:
            _log_failure("delivery_release_failed", exc, _ids(claim))
            return
        if released:
            logger.error("delivery_not_sent", extra={**_ids(claim), "error": error_type})
        else:
            logger.warning("delivery_claim_lost", extra=_ids(claim))


def _elapsed_ms(begun: float) -> int:
    return round((time.monotonic() - begun) * 1000)


def _log_failure(event: str, exc: SQLAlchemyError, ids: dict[str, str | int]) -> None:
    logger.log(db_error_level(exc), event, extra={**ids, **describe_db_error(exc)})


def _ids(claim: DeliveryClaim) -> dict[str, str | int]:
    return {
        "event_id": str(claim.event_id),
        "generation": claim.generation,
        "attempt_number": claim.attempt_number,
    }
