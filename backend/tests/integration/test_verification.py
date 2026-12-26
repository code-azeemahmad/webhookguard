"""Checking the signatures of captured webhooks, through the API (T041, ADR-036)."""

import asyncio
import base64
import hashlib
import hmac
import logging
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import Engine, event, text
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import Pool

from app.common.config import AppEnv, Settings
from app.common.encryption import SecretCipher
from app.db.engine import create_sync_db_engine
from app.main import create_app
from app.modules.signing.reencrypt import ReencryptionResult, SecretReencryptor

pytestmark = pytest.mark.integration

ORIGIN = "http://localhost:8080"
CREDENTIALS = {"email": "a@example.com", "password": "correct horse battery staple"}
DEST = "https://receiver.example.com/hooks"
KEY_1 = "k1:" + base64.b64encode(b"1" * 32).decode()
KEY_2 = "k2:" + base64.b64encode(b"2" * 32).decode()
BODY = b'{"id":"evt_1","raw":"\xc3\xa9"}'
SECRET = "whsec_first-provider-secret"
SECOND = "whsec_second-provider-secret"
THIRD = "whsec_third-provider-secret"
OFF = {
    "enabled": False,
    "provider": None,
    "secret_created_at": None,
    "old_secret_expires_at": None,
    "last_rejected_at": None,
    "last_rejection_reason": None,
}

Sign = Callable[..., dict[str, str]]


def _stripe(secret: str, body: bytes = BODY, age: int = 0) -> dict[str, str]:
    timestamp = int(time.time()) - age
    digest = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256)
    return {"Stripe-Signature": f"t={timestamp},v1={digest.hexdigest()}"}


def _github(secret: str, body: bytes = BODY) -> dict[str, str]:
    digest = hmac.new(secret.encode(), body, hashlib.sha256)
    return {"X-Hub-Signature-256": f"sha256={digest.hexdigest()}"}


def _shopify(secret: str, body: bytes = BODY) -> dict[str, str]:
    digest = hmac.new(secret.encode(), body, hashlib.sha256)
    return {"X-Shopify-Hmac-Sha256": base64.b64encode(digest.digest()).decode()}


PROVIDERS: list[tuple[str, Sign]] = [
    ("stripe", _stripe),
    ("github", _github),
    ("shopify", _shopify),
]


def _settings(database_url: str, redis_url: str, keys: str | None = KEY_1) -> Settings:
    return Settings(
        app_env=AppEnv.TEST,
        database_url=database_url,
        redis_url=redis_url,
        public_base_url=ORIGIN,
        encryption_keys=keys,
    )


@pytest.fixture
async def app(clean_database: str, redis_url: str) -> AsyncIterator[FastAPI]:
    app = create_app(_settings(clean_database, redis_url))
    async with app.router.lifespan_context(app):
        yield app


def _client(app: FastAPI, **headers: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=ORIGIN, headers=headers
    )


@pytest.fixture
async def owner(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with _client(app, Origin=ORIGIN) as client:
        for step, status in (("register", 201), ("login", 200)):
            response = await client.post(f"/api/v1/auth/{step}", json=CREDENTIALS)
            assert response.status_code == status
        yield client


async def _create(owner: httpx.AsyncClient, **settings: Any) -> dict[str, Any]:
    body = {"name": "E", "destination_url": DEST, **settings}
    response = await owner.post("/api/v1/endpoints", json=body)
    assert response.status_code == 201
    data: dict[str, Any] = response.json()["data"]
    return data


@pytest.fixture
async def endpoint(owner: httpx.AsyncClient) -> dict[str, Any]:
    return await _create(owner)


@pytest.fixture
def engine(clean_database: str) -> Iterator[Engine]:
    sync_engine = create_sync_db_engine(
        Settings(app_env=AppEnv.TEST, database_url=clean_database, db_pool_size=2)
    )
    yield sync_engine
    sync_engine.dispose()


def _execute(engine: Engine, sql: str) -> None:
    with engine.begin() as conn:
        conn.execute(text(sql))


def _rows(engine: Engine, sql: str) -> list[tuple[Any, ...]]:
    with engine.connect() as conn:
        return [tuple(row) for row in conn.execute(text(sql))]


def _url(endpoint: dict[str, Any]) -> str:
    return f"/api/v1/endpoints/{endpoint['id']}"


def _verification_url(endpoint: dict[str, Any]) -> str:
    return f"{_url(endpoint)}/signature-verification"


async def _enable(
    owner: httpx.AsyncClient,
    endpoint: dict[str, Any],
    provider: str = "github",
    secret: str = SECRET,
    **body: Any,
) -> dict[str, Any]:
    response = await owner.put(
        _verification_url(endpoint), json={"provider": provider, "secret": secret, **body}
    )
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    data: dict[str, Any] = response.json()["data"]
    return data


async def _shown(owner: httpx.AsyncClient, endpoint: dict[str, Any]) -> dict[str, Any]:
    data: dict[str, Any] = (await owner.get(_url(endpoint))).json()["data"]["verification"]
    return data


async def _capture(
    client: httpx.AsyncClient,
    endpoint: dict[str, Any],
    headers: dict[str, str] | None = None,
    body: bytes = BODY,
) -> httpx.Response:
    return await client.post(
        f"/webhooks/in/{endpoint['capture_token']}", content=body, headers=headers
    )


def _assert_rejected(response: httpx.Response) -> None:
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "SIGNATURE_INVALID"
    assert "event_id" not in response.text


STORED = "SELECT (SELECT count(*) FROM webhook_events), (SELECT count(*) FROM outbox)"


# --- Captures -------------------------------------------------------------------------------


@pytest.mark.parametrize(("provider", "sign"), PROVIDERS)
async def test_only_genuine_requests_are_stored(
    owner: httpx.AsyncClient, endpoint: dict[str, Any], engine: Engine, provider: str, sign: Sign
) -> None:
    unchecked = await _capture(owner, endpoint)
    assert unchecked.status_code == 202
    await _enable(owner, endpoint, provider)

    _assert_rejected(await _capture(owner, endpoint))
    _assert_rejected(await _capture(owner, endpoint, sign(SECOND)))
    _assert_rejected(await _capture(owner, endpoint, sign(SECRET), body=BODY + b" "))
    assert _rows(engine, STORED) == [(1, 1)]

    genuine = await _capture(owner, endpoint, sign(SECRET))
    assert genuine.status_code == 202
    assert _rows(engine, STORED) == [(2, 2)]
    listed = (await owner.get("/api/v1/events")).json()["data"]
    verified = {e["id"]: e["signature_verified"] for e in listed}
    genuine_id, unchecked_id = (r.json()["data"]["event_id"] for r in (genuine, unchecked))
    assert verified == {genuine_id: True, unchecked_id: False}
    detail = (await owner.get(f"/api/v1/events/{genuine_id}")).json()["data"]
    assert detail["signature_verified"] is True


async def test_old_genuine_stripe_request_is_rejected(
    owner: httpx.AsyncClient, endpoint: dict[str, Any], engine: Engine
) -> None:
    await _enable(owner, endpoint, "stripe")

    _assert_rejected(await _capture(owner, endpoint, _stripe(SECRET, age=600)))

    assert (await _shown(owner, endpoint))["last_rejection_reason"] == "expired"
    assert _rows(engine, STORED) == [(0, 0)]


async def test_owner_sees_the_last_rejection_at_most_a_minute_late(
    owner: httpx.AsyncClient, endpoint: dict[str, Any], engine: Engine
) -> None:
    shown = await _enable(owner, endpoint)
    assert (shown["last_rejected_at"], shown["last_rejection_reason"]) == (None, None)

    await _capture(owner, endpoint)
    first = await _shown(owner, endpoint)
    assert first["last_rejection_reason"] == "missing"
    assert first["last_rejected_at"] is not None

    await _capture(owner, endpoint, _github(SECOND))
    assert await _shown(owner, endpoint) == first  # no write for every forged request

    _execute(
        engine,
        "UPDATE endpoint_verification_secrets SET last_rejected_at = now() - interval '61 seconds'",
    )
    await _capture(owner, endpoint, _github(SECOND))
    assert (await _shown(owner, endpoint))["last_rejection_reason"] == "invalid"

    # A new secret starts without the old one's rejections.
    assert (await _enable(owner, endpoint, secret=SECOND))["last_rejected_at"] is None


async def test_rejection_that_cannot_be_noted_is_still_a_rejection(
    owner: httpx.AsyncClient, endpoint: dict[str, Any], engine: Engine
) -> None:
    await _enable(owner, endpoint)
    with engine.begin() as other:
        other.execute(text("SELECT id FROM endpoint_verification_secrets FOR UPDATE"))
        _assert_rejected(await _capture(owner, endpoint))
    assert (await _shown(owner, endpoint))["last_rejected_at"] is None


@contextmanager
def _connections(allowed: int) -> Iterator[list[None]]:
    """Records each connection taken from a pool; those after ``allowed`` fail as if none was
    free."""
    taken: list[None] = []

    def on_checkout(*_: object) -> None:
        taken.append(None)
        if len(taken) > allowed:
            raise PoolTimeoutError("no free connection")

    event.listen(Pool, "checkout", on_checkout)
    try:
        yield taken
    finally:
        event.remove(Pool, "checkout", on_checkout)


async def test_rejection_without_a_free_connection_for_the_note_is_still_a_rejection(
    owner: httpx.AsyncClient, endpoint: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    await _enable(owner, endpoint)

    with _connections(allowed=1) as taken:
        _assert_rejected(await _capture(owner, endpoint))

    assert len(taken) == 2
    assert "rejection_not_noted" in [r.getMessage() for r in caplog.records]


async def test_rejection_with_nothing_to_note_takes_no_second_connection(
    owner: httpx.AsyncClient, endpoint: dict[str, Any]
) -> None:
    await _enable(owner, endpoint)
    await _capture(owner, endpoint)

    with _connections(allowed=1) as taken:
        _assert_rejected(await _capture(owner, endpoint))

    assert len(taken) == 1


async def test_paused_endpoint_answers_before_checking(
    owner: httpx.AsyncClient, endpoint: dict[str, Any]
) -> None:
    await _enable(owner, endpoint)
    await owner.post(f"{_url(endpoint)}/pause")

    response = await _capture(owner, endpoint)

    assert response.json()["error"]["code"] == "ENDPOINT_PAUSED"


async def test_capture_that_waited_for_a_change_follows_it(
    owner: httpx.AsyncClient, endpoint: dict[str, Any], engine: Engine
) -> None:
    await _enable(owner, endpoint)
    with engine.begin() as change:
        change.execute(text("SELECT id FROM webhook_endpoints FOR NO KEY UPDATE"))
        change.execute(text("DELETE FROM endpoint_verification_secrets"))
        capture = asyncio.create_task(_capture(owner, endpoint))
        waiting = text(
            "SELECT count(*) FROM pg_locks WHERE NOT granted"
            " AND pg_backend_pid() = ANY(pg_blocking_pids(pid))"
        )
        for _ in range(100):
            if change.execute(waiting).scalar_one():
                break
            await asyncio.sleep(0.01)
        else:
            pytest.fail("the capture never waited for the change")

    assert (await capture).status_code == 202


@pytest.mark.parametrize("keys", [None, KEY_2])
async def test_request_that_cannot_be_checked_is_never_accepted(
    clean_database: str,
    redis_url: str,
    owner: httpx.AsyncClient,
    endpoint: dict[str, Any],
    engine: Engine,
    caplog: pytest.LogCaptureFixture,
    keys: str | None,
) -> None:
    await _enable(owner, endpoint)
    app = create_app(_settings(clean_database, redis_url, keys))
    async with app.router.lifespan_context(app), _client(app) as client:
        response = await _capture(client, endpoint, _github(SECRET))

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "VERIFICATION_UNAVAILABLE"
    assert int(response.headers["Retry-After"]) > 0
    assert _rows(engine, STORED) == [(0, 0)]
    [record] = [r for r in caplog.records if r.getMessage() == "verification_unavailable"]
    assert record.levelno == logging.ERROR
    assert vars(record)["endpoint_id"] == endpoint["id"]
    assert (await _shown(owner, endpoint))["last_rejected_at"] is None


async def test_secret_copied_to_another_endpoint_is_not_used(
    owner: httpx.AsyncClient, endpoint: dict[str, Any], engine: Engine
) -> None:
    await _enable(owner, endpoint)
    other = await _create(owner)
    _execute(
        engine,
        f"UPDATE endpoint_verification_secrets SET endpoint_id = '{other['id']}'",  # noqa: S608
    )

    assert (await _capture(owner, other, _github(SECRET))).status_code == 503


# --- Duplicates (ADR-022) ---------------------------------------------------------------------


async def test_forgery_cannot_block_or_reveal_a_genuine_event(
    owner: httpx.AsyncClient, engine: Engine
) -> None:
    endpoint = await _create(owner, dedupe_strategy="github")
    delivery = {"X-GitHub-Delivery": "d-1"}
    forged_earlier = await _capture(owner, endpoint, delivery)
    assert forged_earlier.status_code == 202
    await _enable(owner, endpoint)

    genuine = await _capture(owner, endpoint, delivery | _github(SECRET))
    again = await _capture(owner, endpoint, delivery | _github(SECRET))
    _assert_rejected(await _capture(owner, endpoint, delivery))

    assert genuine.status_code == 202
    assert again.status_code == 200
    assert again.json()["data"] == {
        "event_id": genuine.json()["data"]["event_id"],
        "duplicate": True,
    }
    assert _rows(engine, "SELECT dedupe_key FROM webhook_events ORDER BY created_at") == [
        ("github:d-1",),
        ("verified:github:d-1",),
    ]


# --- Settings ---------------------------------------------------------------------------------


async def test_secret_is_never_shown_and_stored_encrypted(
    owner: httpx.AsyncClient,
    endpoint: dict[str, Any],
    engine: Engine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    assert endpoint["verification"] == OFF

    with caplog.at_level(logging.DEBUG):
        shown = await _enable(owner, endpoint, "stripe")
        await _capture(owner, endpoint, _stripe(SECOND))
        await _capture(owner, endpoint, _stripe(SECRET))
        shown = await _shown(owner, endpoint)

    assert shown["enabled"] is True and shown["provider"] == "stripe"
    assert set(shown) == set(OFF)
    listed = await owner.get("/api/v1/endpoints")
    paused = await owner.post(f"{_url(endpoint)}/pause")
    assert listed.json()["data"][0]["verification"] == shown
    assert paused.json()["data"]["verification"] == shown
    assert SECRET not in listed.text + paused.text
    [(key_id, ciphertext)] = _rows(
        engine, "SELECT key_id, ciphertext FROM endpoint_verification_secrets"
    )
    assert key_id == "k1" and SECRET.encode() not in ciphertext
    assert SECRET not in " ".join(repr(vars(r)) for r in caplog.records)


async def test_replaced_secret_works_for_a_day(
    owner: httpx.AsyncClient, endpoint: dict[str, Any], engine: Engine
) -> None:
    await _enable(owner, endpoint, secret=SECRET)
    shown = await _enable(owner, endpoint, secret=SECOND)
    created, old_end = (
        datetime.fromisoformat(shown[k]) for k in ("secret_created_at", "old_secret_expires_at")
    )
    assert old_end - created == timedelta(hours=24)

    for secret in (SECRET, SECOND):
        assert (await _capture(owner, endpoint, _github(secret))).status_code == 202
    refused = await owner.put(
        _verification_url(endpoint), json={"provider": "github", "secret": THIRD}
    )
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "ROTATION_IN_PROGRESS"
    _assert_rejected(await _capture(owner, endpoint, _github(THIRD)))

    _execute(
        engine,
        "UPDATE endpoint_verification_secrets SET created_at = now() - interval '2 days',"
        " expires_at = now() - interval '1 second' WHERE expires_at IS NOT NULL",
    )
    _assert_rejected(await _capture(owner, endpoint, _github(SECRET)))
    assert (await _shown(owner, endpoint))["old_secret_expires_at"] is None
    await _enable(owner, endpoint, secret=THIRD)
    assert len(_rows(engine, "SELECT id FROM endpoint_verification_secrets")) == 2


async def test_replacing_an_unreadable_secret_ends_it_at_once(
    clean_database: str,
    redis_url: str,
    owner: httpx.AsyncClient,
    endpoint: dict[str, Any],
    engine: Engine,
) -> None:
    """Kept, it would answer every forged request with 503 for a day."""
    await _enable(owner, endpoint)
    app = create_app(_settings(clean_database, redis_url, KEY_2))
    async with app.router.lifespan_context(app), _client(app, Origin=ORIGIN) as client:
        assert (await client.post("/api/v1/auth/login", json=CREDENTIALS)).status_code == 200
        shown = await _enable(client, endpoint, secret=SECRET)
        _assert_rejected(await _capture(client, endpoint))
        assert (await _capture(client, endpoint, _github(SECRET))).status_code == 202

    assert shown["old_secret_expires_at"] is None
    [(details,)] = _rows(
        engine, "SELECT details FROM audit_logs WHERE action LIKE '%secret_replaced'"
    )
    assert details == {"provider": "github", "expire_old_now": True}


@pytest.mark.parametrize(
    ("provider", "options", "sign"),
    [("github", {"expire_old_now": True}, _github), ("shopify", {}, _shopify)],
)
async def test_leaked_secret_or_other_provider_ends_older_secrets_at_once(
    owner: httpx.AsyncClient,
    endpoint: dict[str, Any],
    engine: Engine,
    provider: str,
    options: dict[str, Any],
    sign: Sign,
) -> None:
    await _enable(owner, endpoint, secret=SECRET)
    await _enable(owner, endpoint, secret=SECOND)

    shown = await _enable(owner, endpoint, provider, THIRD, **options)

    assert shown["old_secret_expires_at"] is None and shown["provider"] == provider
    for secret in (SECRET, SECOND):
        _assert_rejected(await _capture(owner, endpoint, _github(secret)))
    assert (await _capture(owner, endpoint, sign(THIRD))).status_code == 202
    assert _rows(
        engine,
        "SELECT action, actor_type, details FROM audit_logs"
        " WHERE action LIKE '%verification%' ORDER BY created_at",
    ) == [
        ("endpoint.verification_enabled", "session", {"provider": "github"}),
        (
            "endpoint.verification_secret_replaced",
            "session",
            {"provider": "github", "expire_old_now": False},
        ),
        (
            "endpoint.verification_secret_replaced",
            "session",
            {"provider": provider, "expire_old_now": True},
        ),
    ]


async def test_same_request_again_changes_nothing(
    owner: httpx.AsyncClient, endpoint: dict[str, Any], engine: Engine
) -> None:
    first = await _enable(owner, endpoint)
    assert await _enable(owner, endpoint) == first
    assert len(_rows(engine, "SELECT id FROM endpoint_verification_secrets")) == 1
    audited = "SELECT count(*) FROM audit_logs WHERE action LIKE '%verification%'"
    assert _rows(engine, audited) == [(1,)]


async def test_simultaneous_changes_take_turns(
    owner: httpx.AsyncClient, endpoint: dict[str, Any], engine: Engine
) -> None:
    await _enable(owner, endpoint)

    responses = await asyncio.gather(
        *(
            owner.put(_verification_url(endpoint), json={"provider": "github", "secret": secret})
            for secret in (SECOND, THIRD)
        )
    )

    assert sorted(r.status_code for r in responses) == [200, 409]
    assert len(_rows(engine, "SELECT id FROM endpoint_verification_secrets")) == 2


async def test_turning_off_or_deleting_the_endpoint_removes_the_secrets(
    owner: httpx.AsyncClient, endpoint: dict[str, Any], engine: Engine
) -> None:
    await _enable(owner, endpoint, secret=SECRET)
    await _enable(owner, endpoint, secret=SECOND)

    for _ in range(2):  # idempotent
        assert (await owner.delete(_verification_url(endpoint))).status_code == 200

    assert _rows(engine, "SELECT id FROM endpoint_verification_secrets") == []
    assert await _shown(owner, endpoint) == OFF
    assert (await _capture(owner, endpoint)).status_code == 202
    disabled = "SELECT count(*) FROM audit_logs WHERE action = 'endpoint.verification_disabled'"
    assert _rows(engine, disabled) == [(1,)]

    await _enable(owner, endpoint)
    assert (await owner.delete(_url(endpoint))).status_code == 200
    assert _rows(engine, "SELECT id FROM endpoint_verification_secrets") == []
    gone = await owner.put(
        _verification_url(endpoint), json={"provider": "github", "secret": SECRET}
    )
    assert gone.status_code == 404


async def test_api_key_cannot_change_verification(
    app: FastAPI, owner: httpx.AsyncClient, endpoint: dict[str, Any]
) -> None:
    await _enable(owner, endpoint)
    key = (await owner.post("/api/v1/api-keys", json={"name": "k"})).json()["data"]["key"]

    async with _client(app, Authorization=f"Bearer {key}") as script:
        for method, body in (("PUT", {"provider": "github", "secret": SECOND}), ("DELETE", None)):
            response = await script.request(method, _verification_url(endpoint), json=body)
            assert response.status_code == 403
            assert response.json()["error"]["code"] == "SESSION_REQUIRED"
        assert (await _shown(script, endpoint))["enabled"] is True

    _assert_rejected(await _capture(owner, endpoint, _github(SECOND)))


@pytest.mark.parametrize(
    "body",
    [
        {"provider": "github", "secret": "x" * 15},
        {"provider": "github", "secret": "x" * 256},
        {"provider": "github", "secret": "pasted-with-newline-\n"},
        {"provider": "github", "secret": " pasted-with-space"},
        {"provider": "github", "secret": "not-ascii-secret-é"},
        {"provider": "stripe", "secret": "sk_live_not-a-webhook-secret"},
        {"provider": "stripe", "secret": "whsec_"},
        {"provider": "paypal", "secret": SECRET},
        {"provider": "github"},
        {"secret": SECRET},
        {"provider": "github", "secret": SECRET, "expire_old_now": "yes"},
        {"provider": "github", "secret": SECRET, "extra": 1},
    ],
)
async def test_invalid_settings_change_nothing_and_are_not_echoed(
    owner: httpx.AsyncClient, endpoint: dict[str, Any], engine: Engine, body: dict[str, Any]
) -> None:
    response = await owner.put(_verification_url(endpoint), json=body)

    assert response.status_code == 422
    assert body.get("secret", "absent").strip() not in response.text
    assert _rows(engine, "SELECT id FROM endpoint_verification_secrets") == []


@pytest.mark.parametrize("secret", ["x" * 16, "x" * 255, "with a space inside"])
async def test_secrets_of_every_allowed_length_work(
    owner: httpx.AsyncClient, endpoint: dict[str, Any], secret: str
) -> None:
    await _enable(owner, endpoint, secret=secret)
    assert (await _capture(owner, endpoint, _github(secret))).status_code == 202


async def test_server_without_keys_refuses_new_secrets(
    clean_database: str, redis_url: str, owner: httpx.AsyncClient, endpoint: dict[str, Any]
) -> None:
    app = create_app(_settings(clean_database, redis_url, keys=None))
    async with app.router.lifespan_context(app), _client(app, Origin=ORIGIN) as client:
        assert (await client.post("/api/v1/auth/login", json=CREDENTIALS)).status_code == 200
        response = await client.put(
            _verification_url(endpoint), json={"provider": "github", "secret": SECRET}
        )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "VERIFICATION_UNAVAILABLE"
    assert await _shown(owner, endpoint) == OFF


# --- Changing the encryption key ----------------------------------------------------------------


async def test_reencryption_covers_verification_secrets(
    clean_database: str,
    redis_url: str,
    owner: httpx.AsyncClient,
    endpoint: dict[str, Any],
    engine: Engine,
) -> None:
    await _enable(owner, endpoint)
    assert (await owner.post(f"{_url(endpoint)}/signing-secret")).status_code == 201
    sessions: sessionmaker[Session] = sessionmaker(engine)

    def run(keys: str) -> ReencryptionResult:
        return SecretReencryptor(sessions, SecretCipher.from_keys(SecretStr(keys))).run()

    assert run(KEY_2) == ReencryptionResult(failed=2)
    assert run(f"{KEY_2},{KEY_1}") == ReencryptionResult(changed=2)
    assert run(f"{KEY_2},{KEY_1}") == ReencryptionResult(unchanged=2)

    app = create_app(_settings(clean_database, redis_url, KEY_2))
    async with app.router.lifespan_context(app), _client(app) as client:
        assert (await _capture(client, endpoint, _github(SECRET))).status_code == 202
