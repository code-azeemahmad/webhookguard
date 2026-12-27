"""Ingestion transaction: locking against endpoint changes and atomicity (ADR-018, ADR-020)."""

import asyncio
import contextlib
import re
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import pytest
from sqlalchemy import Connection, RootTransaction, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.common.config import AppEnv, Settings
from app.common.errors import AppError
from app.db.engine import (
    create_async_db_engine,
    create_async_session_factory,
    create_migration_engine,
)
from app.db.tenancy import TenantContext
from app.modules.audit.trail import Actor
from app.modules.auth.models import User
from app.modules.endpoints.capture import CaptureTokenLookup
from app.modules.endpoints.service import EndpointDefaults, EndpointService, IssuedEndpoint
from app.modules.events.models import EventStatus
from app.modules.ingestion import service as ingestion_service
from app.modules.ingestion.request_capture import CapturedRequest
from app.modules.ingestion.service import IngestionService
from app.modules.outbox.models import OutboxRecord

pytestmark = pytest.mark.integration

RECEIVED = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
REQUEST = CapturedRequest(
    method="POST",
    query_string="",
    headers=(("content-type", "application/json"),),
    content_type="application/json",
    body=b"{}",
    received_at=RECEIVED,
)
LOCK_WAIT_TIMEOUT_SECONDS = 10.0
FLOOD_CLIENTS = 8
ROTATE_UNDER_FLOOD_SECONDS = 5.0


@pytest.fixture
async def factory(clean_database: str) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_db_engine(Settings(app_env=AppEnv.TEST, database_url=clean_database))
    try:
        yield create_async_session_factory(engine)
    finally:
        await engine.dispose()


@pytest.fixture
def other_connection(clean_database: str) -> Iterator[Connection]:
    """A second client, standing in for a concurrent endpoint change."""
    engine = create_migration_engine(clean_database)
    try:
        with engine.connect() as conn:
            yield conn
    finally:
        engine.dispose()


async def _endpoint(factory: async_sessionmaker[AsyncSession]) -> IssuedEndpoint:
    async with factory() as session:
        user = User(email="a@example.com", password_hash="unused")
        session.add(user)
        await session.commit()
        tenant = TenantContext(user.id)
    async with factory() as session:
        defaults = EndpointDefaults(
            public_origin="https://wg.example.com", max_attempts=8, timeout_seconds=10
        )
        return await EndpointService(session, defaults).create(
            tenant, Actor.session(), "Stripe", "https://r.example.com/h", None, None
        )


async def _ingest(factory: async_sessionmaker[AsyncSession], token: str) -> uuid.UUID:
    async with factory() as session:
        return (await IngestionService(session).ingest(token, REQUEST)).event_id


async def _counts(factory: async_sessionmaker[AsyncSession]) -> tuple[int, int]:
    async with factory() as session:
        row = (
            await session.execute(
                text("SELECT (SELECT count(*) FROM webhook_events), (SELECT count(*) FROM outbox)")
            )
        ).one()
        return row[0], row[1]


def _backend_pid(conn: Connection) -> int:
    pid: int = conn.execute(text("SELECT pg_backend_pid()")).scalar_one()
    return pid


async def _wait_until_blocked_by(
    factory: async_sessionmaker[AsyncSession], blocker_pid: int, capture: asyncio.Task[object]
) -> None:
    """Return once some backend is blocked by ``blocker_pid`` (the capture, as it is the only
    other client touching this endpoint). Surfaces the capture's own error if it ends early."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + LOCK_WAIT_TIMEOUT_SECONDS
    while loop.time() < deadline:
        if capture.done():
            capture.result()
            raise AssertionError("capture finished without waiting for the endpoint lock")
        async with factory() as session:
            waiting = (
                await session.execute(
                    text(
                        "SELECT count(*) FROM pg_stat_activity "
                        "WHERE :blocker = ANY(pg_blocking_pids(pid))"
                    ),
                    {"blocker": blocker_pid},
                )
            ).scalar_one()
        if waiting:
            return
        await asyncio.sleep(0.02)
    raise AssertionError("capture never waited for the endpoint lock")


def _lock_and_change(conn: Connection, endpoint_id: uuid.UUID, assignment: str) -> None:
    """What the endpoint service does: lock FOR NO KEY UPDATE, then update (uncommitted)."""
    conn.execute(
        text("SELECT 1 FROM webhook_endpoints WHERE id = :id FOR NO KEY UPDATE"),
        {"id": endpoint_id},
    )
    conn.execute(
        text(f"UPDATE webhook_endpoints SET {assignment} WHERE id = :id"),  # noqa: S608
        {"id": endpoint_id},
    )


CHANGES: dict[str, tuple[str, int]] = {
    # assignment, expected status for a capture that was already in flight
    "rotation": ("capture_token_hash = sha256(gen_random_uuid()::text::bytea)", 404),
    "deletion": ("deleted_at = now()", 404),
    "pause": ("paused_at = now()", 503),
}


@asynccontextmanager
async def _capture_behind_change(
    factory: async_sessionmaker[AsyncSession],
    conn: Connection,
    issued: IssuedEndpoint,
    assignment: str,
) -> AsyncIterator[tuple[RootTransaction, "asyncio.Task[uuid.UUID]"]]:
    """An uncommitted endpoint change, and a capture blocked behind it. Always cleaned up."""
    transaction = conn.begin()
    capture: asyncio.Task[uuid.UUID] | None = None
    try:
        await asyncio.to_thread(_lock_and_change, conn, issued.endpoint.id, assignment)
        capture = asyncio.create_task(_ingest(factory, issued.capture_token))
        await _wait_until_blocked_by(factory, await asyncio.to_thread(_backend_pid, conn), capture)
        yield transaction, capture
    finally:
        if transaction.is_active:
            await asyncio.to_thread(transaction.rollback)
        if capture is not None:
            capture.cancel()
            await asyncio.gather(capture, return_exceptions=True)


@pytest.mark.parametrize("change", CHANGES)
async def test_endpoint_change_committed_while_capture_waits_wins(
    factory: async_sessionmaker[AsyncSession], other_connection: Connection, change: str
) -> None:
    issued = await _endpoint(factory)
    assignment, expected_status = CHANGES[change]

    async with _capture_behind_change(factory, other_connection, issued, assignment) as (
        transaction,
        capture,
    ):
        await asyncio.to_thread(transaction.commit)
        with pytest.raises(AppError) as exc:
            await capture

    assert exc.value.status_code == expected_status
    assert await _counts(factory) == (0, 0)


async def test_endpoint_change_rolled_back_lets_the_waiting_capture_through(
    factory: async_sessionmaker[AsyncSession], other_connection: Connection
) -> None:
    issued = await _endpoint(factory)

    async with _capture_behind_change(
        factory, other_connection, issued, CHANGES["rotation"][0]
    ) as (transaction, capture):
        await asyncio.to_thread(transaction.rollback)
        await capture

    assert await _counts(factory) == (1, 1)


async def test_capture_gives_up_with_503_when_the_endpoint_stays_locked(
    factory: async_sessionmaker[AsyncSession],
    other_connection: Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ingestion_service, "CAPTURE_LOCK_TIMEOUT_MS", 300)
    issued = await _endpoint(factory)

    async with _capture_behind_change(factory, other_connection, issued, "name = 'x'") as (
        _,
        capture,
    ):
        with pytest.raises(AppError) as exc:
            await capture

    assert (exc.value.status_code, exc.value.code) == (503, "ENDPOINT_BUSY")
    assert exc.value.headers == {"Retry-After": "5"}
    assert await _counts(factory) == (0, 0)


async def test_endpoint_change_waits_for_a_capture_in_progress(
    factory: async_sessionmaker[AsyncSession], other_connection: Connection
) -> None:
    """The reverse order: a capture holding the lock finishes before the deletion applies."""
    issued = await _endpoint(factory)

    def try_delete(lock_timeout: str) -> None:
        with other_connection.begin():
            other_connection.execute(text(f"SET LOCAL lock_timeout = '{lock_timeout}'"))
            _lock_and_change(other_connection, issued.endpoint.id, CHANGES["deletion"][0])

    async with factory() as session:
        service = IngestionService(session)
        target = await CaptureTokenLookup(session).lock_for_capture(issued.capture_token)
        assert target is not None and target.endpoint_id == issued.endpoint.id
        with pytest.raises(DBAPIError, match="lock timeout"):
            await asyncio.to_thread(try_delete, "200ms")
        await session.rollback()
        # The capture completes, then the deletion applies.
        await service.ingest(issued.capture_token, REQUEST)

    await asyncio.to_thread(try_delete, "5s")
    assert await _counts(factory) == (1, 1)
    with pytest.raises(AppError) as exc:
        await _ingest(factory, issued.capture_token)
    assert exc.value.status_code == 404


async def test_rotation_is_not_starved_by_a_flood_of_captures(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    """FOR SHARE lockers overlap; an owner rotating a leaked token must still get through."""
    issued = await _endpoint(factory)
    stop = asyncio.Event()

    async def flood() -> int:
        captured = 0
        while not stop.is_set():
            with contextlib.suppress(AppError):
                await _ingest(factory, issued.capture_token)
                captured += 1
        return captured

    flooders = [asyncio.create_task(flood()) for _ in range(FLOOD_CLIENTS)]
    try:
        await asyncio.sleep(0.5)
        async with factory() as session:
            defaults = EndpointDefaults(
                public_origin="https://wg.example.com", max_attempts=8, timeout_seconds=10
            )
            rotate = EndpointService(session, defaults).rotate_token(
                TenantContext(issued.endpoint.user_id), Actor.session(), issued.endpoint.id
            )
            await asyncio.wait_for(rotate, timeout=ROTATE_UNDER_FLOOD_SECONDS)
    finally:
        stop.set()
        captured = await asyncio.gather(*flooders)
    assert sum(captured) > 0


async def test_a_new_capture_does_not_overtake_a_waiting_change(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    issued = await _endpoint(factory)
    defaults = EndpointDefaults(
        public_origin="https://wg.example.com", max_attempts=8, timeout_seconds=10
    )
    async with factory() as first, factory() as changing:
        assert await CaptureTokenLookup(first).lock_for_capture(issued.capture_token)
        change = asyncio.create_task(
            EndpointService(changing, defaults).rotate_token(
                TenantContext(issued.endpoint.user_id), Actor.session(), issued.endpoint.id
            )
        )
        await asyncio.sleep(0.5)
        later = asyncio.create_task(_ingest(factory, issued.capture_token))
        await asyncio.sleep(0.5)
        assert not change.done()
        assert not later.done()  # it could share the first one's row lock
        await first.rollback()
        await change

    with pytest.raises(AppError) as exc:
        await later
    assert exc.value.status_code == 404  # the old address
    assert await _counts(factory) == (0, 0)


async def test_event_and_outbox_commit_together_or_not_at_all(
    factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    issued = await _endpoint(factory)

    def broken_record(**values: object) -> OutboxRecord:
        # References a nonexistent event: the FK check fails at commit.
        return OutboxRecord(**{**values, "event_id": uuid.uuid4()})

    monkeypatch.setattr(ingestion_service, "OutboxRecord", broken_record)
    with pytest.raises(IntegrityError):
        await _ingest(factory, issued.capture_token)
    assert await _counts(factory) == (0, 0)


async def test_event_belongs_to_the_endpoint_owner(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    issued = await _endpoint(factory)
    event_id = await _ingest(factory, issued.capture_token)
    async with factory() as session:
        row = (
            await session.execute(
                text(
                    "SELECT e.user_id = w.user_id AND o.user_id = e.user_id, e.status "
                    "FROM webhook_events e JOIN webhook_endpoints w ON w.id = e.endpoint_id "
                    "JOIN outbox o ON o.event_id = e.id WHERE e.id = :id"
                ),
                {"id": event_id},
            )
        ).one()
    assert row[0] is True
    assert row[1] == EventStatus.PENDING


async def test_status_constraint_matches_the_enum(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    async with factory() as session:
        definition = (
            await session.execute(
                text(
                    "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                    "WHERE conname = 'ck_webhook_events_status_known'"
                )
            )
        ).scalar_one()
    assert set(re.findall(r"'([^']+)'::", definition)) == {m.value for m in EventStatus}


async def test_composite_fks_reject_cross_tenant_children(
    factory: async_sessionmaker[AsyncSession], other_connection: Connection
) -> None:
    issued = await _endpoint(factory)
    event_id = await _ingest(factory, issued.capture_token)
    stranger = uuid.uuid4()
    other_connection.execute(
        text("INSERT INTO users (id, email, password_hash) VALUES (:id, 'b@example.com', 'x')"),
        {"id": stranger},
    )
    other_connection.commit()

    statements = {
        "fk_webhook_events_endpoint_id_webhook_endpoints": (
            "INSERT INTO webhook_events (id, user_id, endpoint_id, method, query_string, "
            "headers, body, dedupe_outcome, status, received_at, created_at) "
            "VALUES (gen_random_uuid(), :stranger, :endpoint, 'POST', '', '[]', '', "
            "'disabled', 'pending', now(), now())"
        ),
        "fk_outbox_event_id_webhook_events": (
            "INSERT INTO outbox "
            "(id, user_id, event_id, created_at, available_at, publish_attempts) "
            "VALUES (gen_random_uuid(), :stranger, :event, now(), now(), 0)"
        ),
    }
    for constraint, sql in statements.items():
        with pytest.raises(IntegrityError, match=constraint), other_connection.begin():
            other_connection.execute(
                text(sql),
                {"stranger": stranger, "endpoint": issued.endpoint.id, "event": event_id},
            )


async def test_headers_must_be_a_json_array(
    factory: async_sessionmaker[AsyncSession], other_connection: Connection
) -> None:
    issued = await _endpoint(factory)
    with pytest.raises(IntegrityError, match="ck_webhook_events_headers_array"):
        with other_connection.begin():
            other_connection.execute(
                text(
                    "INSERT INTO webhook_events (id, user_id, endpoint_id, method, query_string, "
                    "headers, body, dedupe_outcome, status, received_at, created_at) "
                    "SELECT gen_random_uuid(), user_id, id, 'POST', '', '{}', '', "
                    "'disabled', 'pending', now(), now() "
                    "FROM webhook_endpoints WHERE id = :id"
                ),
                {"id": issued.endpoint.id},
            )
