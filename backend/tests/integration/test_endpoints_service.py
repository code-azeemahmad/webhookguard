"""Endpoint domain layer against real PostgreSQL (T013, ADR-018)."""

import asyncio
import hashlib
import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
from sqlalchemy import text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.common.config import AppEnv, Settings
from app.common.errors import AppError
from app.db.engine import create_async_db_engine, create_async_session_factory
from app.db.tenancy import TenantContext
from app.modules.audit.models import ActorType
from app.modules.audit.trail import Actor
from app.modules.auth.models import User
from app.modules.endpoints import service as endpoint_service
from app.modules.endpoints.capture import CaptureTokenLookup
from app.modules.endpoints.models import WebhookEndpoint
from app.modules.endpoints.repository import EndpointRepository
from app.modules.endpoints.service import EndpointDefaults, EndpointService

pytestmark = pytest.mark.integration

ORIGIN = "https://wg.example.com"
NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
DEST = "https://receiver.example.com/hooks"
ACTOR = Actor.session()


@pytest.fixture
async def factory(clean_database: str) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_db_engine(Settings(app_env=AppEnv.TEST, database_url=clean_database))
    try:
        yield create_async_session_factory(engine)
    finally:
        await engine.dispose()


async def _tenant(factory: async_sessionmaker[AsyncSession], email: str) -> TenantContext:
    async with factory() as session:
        user = User(email=email, password_hash="unused")
        session.add(user)
        await session.commit()
        return TenantContext(user.id)


def _service(session: AsyncSession) -> EndpointService:
    return EndpointService(
        session,
        EndpointDefaults(public_origin=ORIGIN, max_attempts=8, timeout_seconds=10),
        clock=lambda: NOW,
    )


async def test_create_returns_capture_url_once_and_stores_only_the_hash(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    tenant = await _tenant(factory, "a@example.com")

    async with factory() as session:
        created = await _service(session).create(tenant, ACTOR, "Stripe", DEST, None, None)

    token = created.capture_token
    assert created.capture_url == f"{ORIGIN}/webhooks/in/{token}"
    endpoint = created.endpoint
    assert endpoint.user_id == tenant.tenant_id
    assert endpoint.capture_token_prefix == token[:12]
    assert endpoint.capture_token_hash == hashlib.sha256(token.encode()).digest()
    assert (endpoint.max_attempts, endpoint.timeout_seconds) == (8, 10)
    assert endpoint.paused_at is None and endpoint.deleted_at is None
    assert endpoint.created_at == endpoint.updated_at == NOW


async def test_explicit_delivery_settings_override_defaults(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    tenant = await _tenant(factory, "a@example.com")

    async with factory() as session:
        created = await _service(session).create(tenant, ACTOR, "GitHub", DEST, 3, 25)

    assert (created.endpoint.max_attempts, created.endpoint.timeout_seconds) == (3, 25)


async def test_endpoint_limit_counts_only_non_deleted_endpoints(
    factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(endpoint_service, "MAX_ENDPOINTS_PER_USER", 2)
    tenant = await _tenant(factory, "a@example.com")
    async with factory() as session:
        service = _service(session)
        first = await service.create(tenant, ACTOR, "one", DEST, None, None)
        await service.create(tenant, ACTOR, "two", DEST, None, None)

        with pytest.raises(AppError) as excinfo:
            await service.create(tenant, ACTOR, "three", DEST, None, None)
    assert excinfo.value.status_code == 409
    assert excinfo.value.code == "ENDPOINT_LIMIT_REACHED"

    async with factory() as session:
        await _service(session).delete(tenant, ACTOR, first.endpoint.id)
        assert (await _service(session).create(tenant, ACTOR, "three", DEST, None, None)).endpoint


async def test_capture_lookup_resolves_only_live_tokens(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    tenant = await _tenant(factory, "a@example.com")
    async with factory() as session:
        created = await _service(session).create(tenant, ACTOR, "Stripe", DEST, None, None)
    token = created.capture_token

    async with factory() as session:
        lookup = CaptureTokenLookup(session)
        found = await lookup.lock_for_capture(token)
        assert found is not None and found.endpoint_id == created.endpoint.id
        assert found.tenant == tenant and not found.paused
        assert await lookup.lock_for_capture("wgc_" + "A" * 43) is None
        assert await lookup.lock_for_capture("not-a-token") is None

        await session.execute(
            update(WebhookEndpoint)
            .where(WebhookEndpoint.id == found.endpoint_id)
            .values(paused_at=NOW)
        )
        paused = await lookup.lock_for_capture(token)
        assert paused is not None and paused.paused  # ingestion decides on paused

        await session.execute(
            update(WebhookEndpoint)
            .where(WebhookEndpoint.id == found.endpoint_id)
            .values(deleted_at=NOW)
        )
        assert await lookup.lock_for_capture(token) is None


async def test_endpoints_are_tenant_scoped(factory: async_sessionmaker[AsyncSession]) -> None:
    alice = await _tenant(factory, "a@example.com")
    bob = await _tenant(factory, "b@example.com")
    async with factory() as session:
        created = await _service(session).create(alice, ACTOR, "Stripe", DEST, None, None)

    async with factory() as session:
        assert await EndpointRepository(session, bob).get(created.endpoint.id) is None
        assert await EndpointRepository(session, alice).get(created.endpoint.id) is not None


def _violated_constraint(exc: IntegrityError) -> str | None:
    # asyncpg errors are wrapped twice: SQLAlchemy -> adapter -> asyncpg exception.
    cause = getattr(exc.orig, "__cause__", None)
    name = getattr(cause, "constraint_name", None)
    return name if isinstance(name, str) else None


@pytest.mark.parametrize(
    ("assignment", "constraint"),
    [
        ("max_attempts = 0", "ck_webhook_endpoints_max_attempts_range"),
        ("max_attempts = 21", "ck_webhook_endpoints_max_attempts_range"),
        ("timeout_seconds = 0", "ck_webhook_endpoints_timeout_range"),
        ("timeout_seconds = 31", "ck_webhook_endpoints_timeout_range"),
        ("destination_url = 'http://example.com'", "ck_webhook_endpoints_destination_https"),
        ("destination_url = 'HTTPS://example.com'", "ck_webhook_endpoints_destination_https"),
        ("name = ''", "ck_webhook_endpoints_name_not_empty"),
        ("name = '   '", "ck_webhook_endpoints_name_not_empty"),
        ("capture_token_hash = '\\x00'::bytea", "ck_webhook_endpoints_token_hash_sha256"),
    ],
)
async def test_database_enforces_bounds_and_https(
    factory: async_sessionmaker[AsyncSession], assignment: str, constraint: str
) -> None:
    tenant = await _tenant(factory, "a@example.com")
    async with factory() as session:
        created = await _service(session).create(tenant, ACTOR, "Stripe", DEST, None, None)

    async with factory() as session:
        with pytest.raises(IntegrityError) as excinfo:
            await session.execute(
                text(f"UPDATE webhook_endpoints SET {assignment} WHERE id = :id"),  # noqa: S608
                {"id": created.endpoint.id},
            )
    assert _violated_constraint(excinfo.value) == constraint


async def test_capture_token_hash_is_unique(factory: async_sessionmaker[AsyncSession]) -> None:
    tenant = await _tenant(factory, "a@example.com")
    async with factory() as session:
        service = _service(session)
        first = await service.create(tenant, ACTOR, "one", DEST, None, None)
        second = await service.create(tenant, ACTOR, "two", DEST, None, None)

    async with factory() as session:
        with pytest.raises(IntegrityError) as excinfo:
            await session.execute(
                update(WebhookEndpoint)
                .where(WebhookEndpoint.id == second.endpoint.id)
                .values(capture_token_hash=first.endpoint.capture_token_hash)
            )
    assert _violated_constraint(excinfo.value) == "uq_webhook_endpoints_capture_token_hash"


async def test_concurrent_creates_cannot_exceed_the_limit(
    factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(endpoint_service, "MAX_ENDPOINTS_PER_USER", 3)
    tenant = await _tenant(factory, "a@example.com")
    async with factory() as session:
        for i in range(2):
            await _service(session).create(tenant, ACTOR, f"e{i}", DEST, None, None)

    async def attempt(i: int) -> bool:
        async with factory() as session:
            try:
                await _service(session).create(tenant, ACTOR, f"race{i}", DEST, None, None)
            except AppError as exc:
                assert exc.code == "ENDPOINT_LIMIT_REACHED"
                return False
            return True

    results = await asyncio.gather(*(attempt(i) for i in range(6)))

    assert results.count(True) == 1
    async with factory() as session:
        assert await EndpointRepository(session, tenant).count_live() == 3


async def test_children_can_reference_endpoint_with_tenant(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    async with factory() as session:
        result = await session.execute(
            text(
                "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conrelid = 'webhook_endpoints'::regclass AND contype = 'u'"
            )
        )
        definitions = {row[0]: row[1] for row in result}
    assert definitions == {
        "uq_webhook_endpoints_id_user_id": "UNIQUE (id, user_id)",
        "uq_webhook_endpoints_capture_token_hash": "UNIQUE (capture_token_hash)",
    }


async def test_service_rejects_unsafe_destination_without_writing(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    tenant = await _tenant(factory, "a@example.com")

    async with factory() as session:
        with pytest.raises(AppError) as excinfo:
            await _service(session).create(
                tenant, ACTOR, "Internal", "https://10.0.0.5/hook?token=s3cr3t", None, None
            )

    assert excinfo.value.code == "INVALID_DESTINATION"
    assert excinfo.value.status_code == 422
    assert "s3cr3t" not in excinfo.value.message
    async with factory() as session:
        assert await EndpointRepository(session, tenant).count_live() == 0


@pytest.mark.parametrize(
    ("name", "max_attempts", "timeout_seconds"),
    [
        ("Zero", 0, None),  # explicit 0 must not silently become the default
        ("Many", 21, None),
        ("Slow", None, 0),
        ("Slow", None, 31),
        ("   ", None, None),
        ("bidi\u202eflip", None, None),
        ("line\u2028break", None, None),
    ],
)
async def test_service_validates_name_and_delivery_settings(
    factory: async_sessionmaker[AsyncSession],
    name: str,
    max_attempts: int | None,
    timeout_seconds: int | None,
) -> None:
    tenant = await _tenant(factory, "a@example.com")

    async with factory() as session:
        with pytest.raises(AppError) as excinfo:
            await _service(session).create(tenant, ACTOR, name, DEST, max_attempts, timeout_seconds)

    assert (excinfo.value.code, excinfo.value.status_code) == ("INVALID_ENDPOINT_SETTINGS", 422)


async def test_destination_is_stored_normalised(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    tenant = await _tenant(factory, "a@example.com")

    async with factory() as session:
        created = await _service(session).create(
            tenant, ACTOR, "Upper", "HTTPS://Receiver.Example.COM/Hooks?A=1", None, None
        )

    assert created.endpoint.destination_url == "https://receiver.example.com/Hooks?A=1"


def test_defaults_come_from_settings() -> None:
    settings = Settings(
        app_env=AppEnv.TEST,
        public_base_url=ORIGIN + "/",
        default_retry_limit=5,
        default_delivery_timeout=12.2,
    )

    defaults = EndpointDefaults.from_settings(settings)

    assert defaults == EndpointDefaults(public_origin=ORIGIN, max_attempts=5, timeout_seconds=13)


async def test_actor_type_constraint_matches_the_enum(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    async with factory() as session:
        definition = (
            await session.execute(
                text(
                    "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                    "WHERE conname = 'ck_audit_logs_actor_type_known'"
                )
            )
        ).scalar_one()

    allowed = set(re.findall(r"'([^']+)'::", definition))
    assert allowed == {member.value for member in ActorType}
