"""Request limits per tenant, against the deployed Redis user (T044, ADR-033)."""

import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager

import httpx
import pytest
from fastapi import FastAPI
from redis import Redis as SyncRedis
from redis.asyncio import Redis

from app.common import rate_limits
from app.common.config import AppEnv, Settings
from app.common.rate_limits import KEY_PREFIX, RateLimit, RateLimiter, Window
from app.main import create_app

pytestmark = pytest.mark.integration

ORIGIN = "http://localhost:8080"
PASSWORD = "correct horse battery staple"
UNKNOWN = uuid.UUID(int=0)
NOON = 1_800_000_000 - 1_800_000_000 % 86_400 + 43_200  # the start of a minute and of an hour


@pytest.fixture
async def redis(redis_acl_urls: dict[str, str]) -> AsyncIterator[Redis]:
    """Logged in as the API does when deployed."""
    client = Redis.from_url(redis_acl_urls["wg_api"])
    yield client
    await client.aclose()


@pytest.fixture
def admin_redis(redis_url: str) -> Iterator[SyncRedis]:
    client = SyncRedis.from_url(redis_url)
    yield client
    client.close()


@pytest.fixture(autouse=True)
def patient_limiter(monkeypatch: pytest.MonkeyPatch) -> None:
    """On a busy machine a slow answer would let a request through that must be refused."""
    monkeypatch.setattr(rate_limits, "REDIS_TIMEOUT_SECONDS", 10)


class Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def _limit(*windows: Window) -> RateLimit:
    return RateLimit(f"test-{uuid.uuid4().hex}", windows)


async def test_requests_over_the_limit_wait_for_the_next_window(redis: Redis) -> None:
    clock = Clock(NOON + 20.5)
    limiter, limit, tenant = RateLimiter(redis, clock), _limit(Window(2, 60)), uuid.uuid4()

    answers = [await limiter.seconds_to_wait(limit, tenant) for _ in range(3)]
    assert answers == [None, None, 40]

    clock.now = NOON + 60
    assert await limiter.seconds_to_wait(limit, tenant) is None


async def test_tenants_and_limits_are_counted_apart(redis: Redis) -> None:
    limiter, limit, tenant = RateLimiter(redis, Clock(NOON)), _limit(Window(1, 60)), uuid.uuid4()
    assert await limiter.seconds_to_wait(limit, tenant) is None
    assert await limiter.seconds_to_wait(limit, tenant) is not None

    assert await limiter.seconds_to_wait(limit, uuid.uuid4()) is None
    assert await limiter.seconds_to_wait(_limit(Window(1, 60)), tenant) is None


async def test_refused_requests_do_not_use_up_the_day(redis: Redis) -> None:
    clock = Clock(NOON)
    limiter, tenant = RateLimiter(redis, clock), uuid.uuid4()
    limit = _limit(Window(1, 60), Window(2, 86_400))
    assert await limiter.seconds_to_wait(limit, tenant) is None
    for _ in range(5):
        assert await limiter.seconds_to_wait(limit, tenant) == 60

    clock.now += 60
    assert await limiter.seconds_to_wait(limit, tenant) is None
    clock.now += 60
    assert await limiter.seconds_to_wait(limit, tenant) == 43_200 - 120


async def test_counters_expire(redis: Redis, admin_redis: SyncRedis) -> None:
    limit = _limit(Window(5, 60), Window(9, 86_400))
    await RateLimiter(redis).seconds_to_wait(limit, uuid.uuid4())

    keys = list(admin_redis.scan_iter(f"{KEY_PREFIX}{limit.name}:*"))
    assert len(keys) == 2
    assert all(0 < admin_redis.ttl(key) <= 86_400 for key in keys)


# --- routes ---------------------------------------------------------------------------------


@pytest.fixture
async def app(clean_database: str, redis_acl_urls: dict[str, str]) -> AsyncIterator[FastAPI]:
    app = create_app(
        Settings(
            app_env=AppEnv.TEST,
            database_url=clean_database,
            redis_url=redis_acl_urls["wg_api"],
            public_base_url=ORIGIN,
        )
    )
    async with app.router.lifespan_context(app):
        yield app


def _client(app: FastAPI, **headers: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=ORIGIN, headers=headers
    )


@asynccontextmanager
async def _owner(app: FastAPI, email: str) -> AsyncIterator[httpx.AsyncClient]:
    async with _client(app, Origin=ORIGIN) as client:
        creds = {"email": email, "password": PASSWORD}
        assert (await client.post("/api/v1/auth/register", json=creds)).status_code == 201
        assert (await client.post("/api/v1/auth/login", json=creds)).status_code == 200
        yield client


E = f"/api/v1/endpoints/{UNKNOWN}"
V = f"/api/v1/events/{UNKNOWN}"
LIMITED = [
    ("password_changes", "POST", "/api/v1/auth/password"),
    ("replays", "POST", f"{V}/replay"),
    ("event_reads", "GET", "/api/v1/events"),
    ("event_reads", "GET", V),
    ("event_reads", "GET", "/api/v1/usage"),
    ("event_reads", "GET", "/api/v1/analytics/overview"),
    ("event_reads", "GET", "/api/v1/analytics/report"),
    ("event_reads", "GET", f"{V}/attempts"),
    ("changes", "POST", "/api/v1/endpoints"),
    ("changes", "PATCH", E),
    ("changes", "DELETE", E),
    ("changes", "POST", f"{E}/pause"),
    ("changes", "POST", f"{E}/resume"),
    ("changes", "POST", f"{E}/rotate-token"),
    ("changes", "POST", f"{E}/signing-secret"),
    ("changes", "DELETE", f"{E}/signing-secret"),
    ("changes", "PUT", f"{E}/signature-verification"),
    ("changes", "DELETE", f"{E}/signature-verification"),
    ("changes", "POST", "/api/v1/api-keys"),
]


@pytest.fixture
def tiny_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    """One request a day for each limit, so that no window can end during the test."""
    for limit in (rate_limits.REPLAYS, rate_limits.EVENT_READS, rate_limits.CHANGES):
        monkeypatch.setitem(vars(limit), "windows", (Window(1, 86_400),))


@pytest.mark.parametrize(("name", "method", "path"), LIMITED)
async def test_route_is_limited(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, name: str, method: str, path: str
) -> None:
    # Only the named limit is tiny, so a route with one of the others fails here.
    limit: RateLimit = getattr(rate_limits, name.upper())
    monkeypatch.setitem(vars(limit), "windows", (Window(1, 86_400),))
    async with _owner(app, "a@example.com") as owner, _owner(app, "b@example.com") as other:
        first = await owner.request(method, path)
        second = await owner.request(method, path)
        others_first = await other.request(method, path)

    assert first.status_code != 429
    assert second.status_code == 429
    assert second.json()["error"]["code"] == "RATE_LIMITED"
    assert 0 < int(second.headers["Retry-After"]) <= 86_400
    assert others_first.status_code != 429


async def test_every_other_unsafe_route_is_known_to_have_no_limit(app: FastAPI) -> None:
    # A new route must be put in one list or the other. Nginx limits the auth and capture routes.
    async with _client(app) as client:
        schema = (await client.get("/openapi.json")).json()
    unsafe = {
        (
            method.upper(),
            path.replace("{endpoint_id}", str(UNKNOWN))
            .replace("{key_id}", str(UNKNOWN))
            .replace("{event_id}", str(UNKNOWN)),
        )
        for path, item in schema["paths"].items()
        for method in item
        if method != "get"
    }
    limited = {(method, path) for _, method, path in LIMITED if method != "GET"}
    assert unsafe - limited == {
        ("POST", "/api/v1/auth/register"),
        ("POST", "/api/v1/auth/login"),
        ("POST", "/api/v1/auth/logout"),
        ("POST", "/api/v1/auth/sessions/end-others"),
        ("DELETE", f"/api/v1/api-keys/{UNKNOWN}"),
        ("POST", "/webhooks/in/{token}"),
    }


@pytest.mark.usefixtures("tiny_limits")
async def test_session_and_api_keys_share_the_limits_of_their_account(app: FastAPI) -> None:
    async with _owner(app, "a@example.com") as owner:
        key = (await owner.post("/api/v1/api-keys", json={"name": "ci"})).json()["data"]["key"]
        async with _client(app, Authorization=f"Bearer {key}") as script:
            assert (await script.get("/api/v1/events")).status_code == 200
            assert (await owner.get("/api/v1/events")).status_code == 429
            assert (await script.get("/api/v1/events")).status_code == 429


@pytest.mark.usefixtures("tiny_limits")
async def test_stolen_key_cannot_stop_its_owner_from_revoking_it(app: FastAPI) -> None:
    async with _owner(app, "a@example.com") as owner:
        key = (await owner.post("/api/v1/api-keys", json={"name": "ci"})).json()["data"]
        async with _client(app, Authorization=f"Bearer {key['key']}") as thief:
            assert (await thief.patch(E, json={})).status_code == 429  # the limit is used up

            assert (await owner.delete(f"/api/v1/api-keys/{key['id']}")).status_code == 200
            assert (await thief.get("/api/v1/endpoints")).status_code == 401


@pytest.mark.usefixtures("tiny_limits")
async def test_refused_change_changes_nothing(app: FastAPI) -> None:
    body = {"name": "E", "destination_url": "https://receiver.example.com/h"}
    async with _owner(app, "a@example.com") as owner:
        assert (await owner.post("/api/v1/endpoints", json=body)).status_code == 201
        assert (await owner.post("/api/v1/endpoints", json=body)).status_code == 429
        assert len((await owner.get("/api/v1/endpoints")).json()["data"]) == 1


@pytest.mark.usefixtures("tiny_limits")
async def test_requests_without_a_credential_are_not_counted(app: FastAPI) -> None:
    async with _client(app) as anonymous:
        for _ in range(3):
            assert (await anonymous.get("/api/v1/events")).status_code == 401


async def test_api_works_while_redis_is_down(clean_database: str) -> None:
    settings = Settings(
        app_env=AppEnv.TEST,
        database_url=clean_database,
        redis_url="redis://127.0.0.1:1/0",
        public_base_url=ORIGIN,
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app), _owner(app, "a@example.com") as owner:
        assert (await owner.get("/api/v1/events")).status_code == 200
        body = {"name": "E", "destination_url": "https://receiver.example.com/h"}
        created = await owner.post("/api/v1/endpoints", json=body)
        assert created.status_code == 201
        token = created.json()["data"]["capture_token"]
        assert (await owner.post(f"/webhooks/in/{token}", content=b"{}")).status_code == 202
