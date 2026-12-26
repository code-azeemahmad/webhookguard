"""Endpoint update, pause/resume, delete and token rotation, with audit records (T014).

ADR-018 (lifecycle semantics) and ADR-019 (audit records).
"""

import asyncio
import hashlib
import json
import uuid
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.common.config import AppEnv, Settings
from app.common.errors import AppError
from app.db.engine import create_async_db_engine, create_async_session_factory
from app.db.tenancy import TenantContext
from app.modules.audit.models import ActorType, AuditLog
from app.modules.audit.repository import AuditRepository
from app.modules.audit.trail import Actor
from app.modules.auth.models import User
from app.modules.endpoints.capture import CaptureTokenLookup
from app.modules.endpoints.models import WebhookEndpoint
from app.modules.endpoints.service import (
    EndpointDefaults,
    EndpointService,
    EndpointUpdate,
    IssuedEndpoint,
)

pytestmark = pytest.mark.integration

ORIGIN = "https://wg.example.com"
START = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
DEST = "https://receiver.example.com/hooks?token=s3cr3t"
SESSION = Actor.session()
KEY_ID = uuid.uuid4()
KEY = Actor.api_key(KEY_ID, "wgk_abcdefgh")


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now

    def advance(self) -> datetime:
        self.now += timedelta(minutes=1)
        return self.now


@pytest.fixture
async def factory(clean_database: str) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_db_engine(Settings(app_env=AppEnv.TEST, database_url=clean_database))
    try:
        yield create_async_session_factory(engine)
    finally:
        await engine.dispose()


@pytest.fixture
def clock() -> Clock:
    return Clock()


async def _tenant(factory: async_sessionmaker[AsyncSession], email: str) -> TenantContext:
    async with factory() as session:
        user = User(email=email, password_hash="unused")
        session.add(user)
        await session.commit()
        return TenantContext(user.id)


def _service(session: AsyncSession, clock: Clock) -> EndpointService:
    defaults = EndpointDefaults(public_origin=ORIGIN, max_attempts=8, timeout_seconds=10)
    return EndpointService(session, defaults, clock=clock)


async def _create(
    factory: async_sessionmaker[AsyncSession], clock: Clock, tenant: TenantContext
) -> IssuedEndpoint:
    async with factory() as session:
        return await _service(session, clock).create(tenant, SESSION, "Stripe", DEST, None, None)


async def _audit(
    factory: async_sessionmaker[AsyncSession], tenant: TenantContext
) -> Sequence[AuditLog]:
    async with factory() as session:
        return await AuditRepository(session, tenant).list_recent()


async def test_create_records_audit_without_destination_secrets(
    factory: async_sessionmaker[AsyncSession], clock: Clock
) -> None:
    tenant = await _tenant(factory, "a@example.com")

    created = await _create(factory, clock, tenant)

    [record] = await _audit(factory, tenant)
    assert (record.action, record.resource_type) == ("endpoint.created", "endpoint")
    assert record.resource_id == created.endpoint.id
    assert (record.actor_type, record.actor_api_key_id) == ("session", None)
    assert record.created_at == START
    assert record.details["destination_host"] == "receiver.example.com"
    assert "s3cr3t" not in json.dumps(record.details)


async def test_update_applies_changes_and_audits_the_diff(
    factory: async_sessionmaker[AsyncSession], clock: Clock
) -> None:
    tenant = await _tenant(factory, "a@example.com")
    created = await _create(factory, clock, tenant)
    later = clock.advance()

    async with factory() as session:
        updated = await _service(session, clock).update(
            tenant,
            SESSION,
            created.endpoint.id,
            EndpointUpdate(
                name="Stripe live",
                destination_url="HTTPS://New.Example.com/h?token=other",
                max_attempts=3,
            ),
        )

    assert updated.name == "Stripe live"
    assert updated.destination_url == "https://new.example.com/h?token=other"
    assert (updated.max_attempts, updated.timeout_seconds) == (3, 10)
    assert updated.updated_at == later and updated.created_at == START
    record = (await _audit(factory, tenant))[0]
    assert record.action == "endpoint.updated"
    assert (record.actor_type, record.actor_api_key_id) == ("session", None)
    assert record.details == {
        "changes": {
            "name": {"old": "Stripe", "new": "Stripe live"},
            "destination_url": {"changed": True, "new_host": "new.example.com"},
            "max_attempts": {"old": 8, "new": 3},
        }
    }


async def test_api_key_cannot_change_the_destination(
    factory: async_sessionmaker[AsyncSession], clock: Clock
) -> None:
    # With a stolen key: point the endpoint elsewhere, replay, and read the payloads (ADR-033).
    tenant = await _tenant(factory, "a@example.com")
    endpoint_id = (await _create(factory, clock, tenant)).endpoint.id
    update = EndpointUpdate(name="Mine", destination_url="https://evil.example.com/h")

    async with factory() as session:
        with pytest.raises(AppError) as refused:
            await _service(session, clock).update(tenant, KEY, endpoint_id, update)

    assert (refused.value.code, refused.value.status_code) == ("SESSION_REQUIRED", 403)
    async with factory() as session:
        endpoint = await _service(session, clock).get(tenant, endpoint_id)
    assert (endpoint.name, endpoint.destination_url) == ("Stripe", DEST)
    assert [r.action for r in await _audit(factory, tenant)] == ["endpoint.created"]


async def test_api_key_can_change_other_settings_and_repeat_the_destination(
    factory: async_sessionmaker[AsyncSession], clock: Clock
) -> None:
    tenant = await _tenant(factory, "a@example.com")
    endpoint_id = (await _create(factory, clock, tenant)).endpoint.id
    clock.advance()
    same_url = DEST.replace("https://receiver", "HTTPS://Receiver")
    update = EndpointUpdate(name="Live", destination_url=same_url)

    async with factory() as session:
        updated = await _service(session, clock).update(tenant, KEY, endpoint_id, update)

    assert (updated.name, updated.destination_url) == ("Live", DEST)
    record = (await _audit(factory, tenant))[0]
    assert (record.actor_type, record.actor_api_key_id) == ("api_key", KEY_ID)
    assert record.actor_api_key_prefix == "wgk_abcdefgh"


async def test_update_without_effective_changes_records_nothing(
    factory: async_sessionmaker[AsyncSession], clock: Clock
) -> None:
    tenant = await _tenant(factory, "a@example.com")
    created = await _create(factory, clock, tenant)
    clock.advance()

    async with factory() as session:
        same = await _service(session, clock).update(
            tenant, SESSION, created.endpoint.id, EndpointUpdate(name="Stripe")
        )

    assert same.updated_at == START
    assert [r.action for r in await _audit(factory, tenant)] == ["endpoint.created"]


@pytest.mark.parametrize(
    ("update", "code"),
    [
        (EndpointUpdate(), "INVALID_ENDPOINT_SETTINGS"),
        (EndpointUpdate(name="  "), "INVALID_ENDPOINT_SETTINGS"),
        (EndpointUpdate(max_attempts=0), "INVALID_ENDPOINT_SETTINGS"),
        (EndpointUpdate(timeout_seconds=31), "INVALID_ENDPOINT_SETTINGS"),
        (EndpointUpdate(destination_url="https://10.0.0.1/h"), "INVALID_DESTINATION"),
    ],
)
async def test_update_validates_input(
    factory: async_sessionmaker[AsyncSession], clock: Clock, update: EndpointUpdate, code: str
) -> None:
    tenant = await _tenant(factory, "a@example.com")
    created = await _create(factory, clock, tenant)

    async with factory() as session:
        with pytest.raises(AppError) as excinfo:
            await _service(session, clock).update(tenant, SESSION, created.endpoint.id, update)

    assert (excinfo.value.code, excinfo.value.status_code) == (code, 422)


async def test_pause_and_resume_are_idempotent_and_audited_once(
    factory: async_sessionmaker[AsyncSession], clock: Clock
) -> None:
    tenant = await _tenant(factory, "a@example.com")
    created = await _create(factory, clock, tenant)
    endpoint_id = created.endpoint.id

    paused_at = clock.advance()
    async with factory() as session:
        service = _service(session, clock)
        paused = await service.pause(tenant, SESSION, endpoint_id)
        clock.advance()
        again = await service.pause(tenant, SESSION, endpoint_id)
    assert paused.paused_at == paused_at and again.paused_at == paused_at

    resumed_at = clock.advance()
    async with factory() as session:
        service = _service(session, clock)
        resumed = await service.resume(tenant, SESSION, endpoint_id)
        await service.resume(tenant, SESSION, endpoint_id)
    assert resumed.paused_at is None and resumed.updated_at == resumed_at

    actions = [r.action for r in await _audit(factory, tenant)]
    assert actions == ["endpoint.resumed", "endpoint.paused", "endpoint.created"]


async def test_rotate_token_invalidates_the_old_token(
    factory: async_sessionmaker[AsyncSession], clock: Clock
) -> None:
    tenant = await _tenant(factory, "a@example.com")
    created = await _create(factory, clock, tenant)
    clock.advance()  # distinct timestamps: audit records are ordered by created_at

    async with factory() as session:
        rotated = await _service(session, clock).rotate_token(tenant, SESSION, created.endpoint.id)

    assert rotated.capture_token != created.capture_token
    assert rotated.capture_url == f"{ORIGIN}/webhooks/in/{rotated.capture_token}"
    assert rotated.endpoint.capture_token_hash == (
        hashlib.sha256(rotated.capture_token.encode()).digest()
    )
    async with factory() as session:
        lookup = CaptureTokenLookup(session)
        assert await lookup.lock_for_capture(created.capture_token) is None
        found = await lookup.lock_for_capture(rotated.capture_token)
        assert found is not None and found.endpoint_id == created.endpoint.id
    record = (await _audit(factory, tenant))[0]
    assert record.action == "endpoint.token_rotated"
    assert record.details == {"capture_token_prefix": rotated.capture_token[:12]}


async def test_deleted_endpoint_disappears_and_rejects_every_operation(
    factory: async_sessionmaker[AsyncSession], clock: Clock
) -> None:
    tenant = await _tenant(factory, "a@example.com")
    created = await _create(factory, clock, tenant)
    endpoint_id = created.endpoint.id
    clock.advance()

    async with factory() as session:
        service = _service(session, clock)
        await service.delete(tenant, SESSION, endpoint_id)
        assert await service.list_endpoints(tenant) == []
        assert await CaptureTokenLookup(session).lock_for_capture(created.capture_token) is None
        for operation in (
            service.get(tenant, endpoint_id),
            service.update(tenant, SESSION, endpoint_id, EndpointUpdate(name="x")),
            service.pause(tenant, SESSION, endpoint_id),
            service.resume(tenant, SESSION, endpoint_id),
            service.rotate_token(tenant, SESSION, endpoint_id),
            service.delete(tenant, SESSION, endpoint_id),
        ):
            with pytest.raises(AppError) as excinfo:
                await operation
            assert (excinfo.value.code, excinfo.value.status_code) == ("ENDPOINT_NOT_FOUND", 404)

    actions = [r.action for r in await _audit(factory, tenant)]
    assert actions == ["endpoint.deleted", "endpoint.created"]


async def test_other_tenants_endpoints_are_not_found_and_unchanged(
    factory: async_sessionmaker[AsyncSession], clock: Clock
) -> None:
    alice = await _tenant(factory, "a@example.com")
    bob = await _tenant(factory, "b@example.com")
    created = await _create(factory, clock, alice)
    endpoint_id = created.endpoint.id

    async with factory() as session:
        service = _service(session, clock)
        assert await service.list_endpoints(bob) == []
        for operation in (
            service.get(bob, endpoint_id),
            service.update(bob, SESSION, endpoint_id, EndpointUpdate(name="x")),
            service.pause(bob, SESSION, endpoint_id),
            service.resume(bob, SESSION, endpoint_id),
            service.delete(bob, SESSION, endpoint_id),
            service.rotate_token(bob, SESSION, endpoint_id),
        ):
            with pytest.raises(AppError) as excinfo:
                await operation
            assert excinfo.value.code == "ENDPOINT_NOT_FOUND"

    async with factory() as session:
        endpoint = await _service(session, clock).get(alice, endpoint_id)
    assert (endpoint.name, endpoint.paused_at, endpoint.deleted_at) == ("Stripe", None, None)
    assert await _audit(factory, bob) == []
    assert len(await _audit(factory, alice)) == 1


async def test_list_returns_live_endpoints_newest_first(
    factory: async_sessionmaker[AsyncSession], clock: Clock
) -> None:
    tenant = await _tenant(factory, "a@example.com")
    first = await _create(factory, clock, tenant)
    clock.advance()
    second = await _create(factory, clock, tenant)

    async with factory() as session:
        listed = await _service(session, clock).list_endpoints(tenant)

    assert [e.id for e in listed] == [second.endpoint.id, first.endpoint.id]


async def test_concurrent_updates_chain_their_audit_diffs(
    factory: async_sessionmaker[AsyncSession], clock: Clock
) -> None:
    tenant = await _tenant(factory, "a@example.com")
    created = await _create(factory, clock, tenant)
    clock.advance()

    async def rename(name: str) -> None:
        async with factory() as session:
            await _service(session, clock).update(
                tenant, SESSION, created.endpoint.id, EndpointUpdate(name=name)
            )

    await asyncio.gather(rename("first"), rename("second"))

    updates = [r for r in await _audit(factory, tenant) if r.action == "endpoint.updated"]
    diffs = sorted((r.details["changes"]["name"] for r in updates), key=lambda d: d["old"])
    # Serialized by the row lock: one diff starts from the original name, the other from
    # the first writer's result, so no change is lost from the audit trail.
    assert len(diffs) == 2
    first, second = (diffs[0], diffs[1]) if diffs[0]["old"] == "Stripe" else (diffs[1], diffs[0])
    assert first["old"] == "Stripe" and second["old"] == first["new"]


async def test_concurrent_pauses_record_one_audit_entry(
    factory: async_sessionmaker[AsyncSession], clock: Clock
) -> None:
    tenant = await _tenant(factory, "a@example.com")
    created = await _create(factory, clock, tenant)
    clock.advance()

    async def pause() -> None:
        async with factory() as session:
            await _service(session, clock).pause(tenant, SESSION, created.endpoint.id)

    await asyncio.gather(*(pause() for _ in range(5)))

    actions = [r.action for r in await _audit(factory, tenant)]
    assert actions.count("endpoint.paused") == 1


BROKEN_ACTOR = Actor(ActorType.API_KEY)  # violates ck_audit_logs_api_key_actor_has_key


@pytest.mark.parametrize("operation", ["update", "pause", "rotate_token", "delete"])
async def test_change_rolls_back_when_its_audit_record_fails(
    factory: async_sessionmaker[AsyncSession], clock: Clock, operation: str
) -> None:
    tenant = await _tenant(factory, "a@example.com")
    created = await _create(factory, clock, tenant)
    endpoint_id = created.endpoint.id
    clock.advance()

    async with factory() as session:
        service = _service(session, clock)
        with pytest.raises(IntegrityError):
            if operation == "update":
                await service.update(tenant, BROKEN_ACTOR, endpoint_id, EndpointUpdate(name="x"))
            else:
                await getattr(service, operation)(tenant, BROKEN_ACTOR, endpoint_id)

    async with factory() as session:
        endpoint = await _service(session, clock).get(tenant, endpoint_id)
    assert (endpoint.name, endpoint.paused_at, endpoint.deleted_at) == ("Stripe", None, None)
    assert endpoint.capture_token_hash == created.endpoint.capture_token_hash
    assert endpoint.updated_at == START
    assert [r.action for r in await _audit(factory, tenant)] == ["endpoint.created"]


async def _row_is_unlocked(
    factory: async_sessionmaker[AsyncSession], endpoint_id: uuid.UUID
) -> None:
    async with factory() as session:
        await session.execute(text("SET LOCAL lock_timeout = '1s'"))
        await session.execute(
            update(WebhookEndpoint).where(WebhookEndpoint.id == endpoint_id).values(name="probe")
        )
        await session.rollback()


@pytest.mark.parametrize("path", ["noop_update", "invalid_update", "repeat_pause", "repeat_resume"])
async def test_row_lock_is_released_on_noop_and_error_paths(
    factory: async_sessionmaker[AsyncSession], clock: Clock, path: str
) -> None:
    tenant = await _tenant(factory, "a@example.com")
    created = await _create(factory, clock, tenant)
    endpoint_id = created.endpoint.id

    async with factory() as session:
        service = _service(session, clock)
        if path == "noop_update":
            await service.update(tenant, SESSION, endpoint_id, EndpointUpdate(name="Stripe"))
        elif path == "invalid_update":
            with pytest.raises(AppError):
                await service.update(
                    tenant, SESSION, endpoint_id, EndpointUpdate(destination_url="http://x.y")
                )
        elif path == "repeat_pause":
            await service.pause(tenant, SESSION, endpoint_id)
            await service.pause(tenant, SESSION, endpoint_id)
        else:
            await service.resume(tenant, SESSION, endpoint_id)
        # The session stays open: only a commit/rollback inside the service frees the lock.
        await _row_is_unlocked(factory, endpoint_id)


async def test_locked_read_refreshes_values_loaded_earlier_in_the_session(
    factory: async_sessionmaker[AsyncSession], clock: Clock
) -> None:
    tenant = await _tenant(factory, "a@example.com")
    created = await _create(factory, clock, tenant)
    endpoint_id = created.endpoint.id

    async with factory() as session:
        service = _service(session, clock)
        assert (await service.get(tenant, endpoint_id)).name == "Stripe"  # now cached
        await session.commit()
        async with factory() as other:
            await other.execute(
                update(WebhookEndpoint)
                .where(WebhookEndpoint.id == endpoint_id)
                .values(name="Renamed")
            )
            await other.commit()
        clock.advance()
        await service.update(tenant, SESSION, endpoint_id, EndpointUpdate(name="Final"))

    record = (await _audit(factory, tenant))[0]
    assert record.details["changes"]["name"] == {"old": "Renamed", "new": "Final"}
