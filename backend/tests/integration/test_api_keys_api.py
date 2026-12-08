"""API key lifecycle and Bearer authentication through the HTTP API (ADR-016)."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text

from app.api.principal import CurrentUser
from app.common.config import AppEnv, Settings
from app.db.engine import create_migration_engine
from app.main import create_app

pytestmark = pytest.mark.integration

ORIGIN = "http://localhost:8080"
PASSWORD = "correct horse battery staple"
KEYS = "/api/v1/api-keys"
PROBE = "/api/v1/_probe"


@pytest.fixture
def app(clean_database: str, redis_url: str) -> FastAPI:
    app = create_app(
        Settings(
            app_env=AppEnv.TEST,
            database_url=clean_database,
            redis_url=redis_url,
            public_base_url=ORIGIN,
        )
    )

    # Stand-in for future state-changing resource routes that accept either credential.
    @app.post(PROBE)
    async def probe(user: CurrentUser) -> dict[str, str]:
        return {"email": user.email}

    return app


@pytest.fixture
async def lifespan(app: FastAPI) -> AsyncIterator[FastAPI]:
    async with app.router.lifespan_context(app):
        yield app


def _client(app: FastAPI, **headers: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=ORIGIN, headers=headers
    )


@asynccontextmanager
async def _session_client(app: FastAPI, email: str) -> AsyncIterator[httpx.AsyncClient]:
    async with _client(app, Origin=ORIGIN) as client:
        creds = {"email": email, "password": PASSWORD}
        assert (await client.post("/api/v1/auth/register", json=creds)).status_code == 201
        assert (await client.post("/api/v1/auth/login", json=creds)).status_code == 200
        yield client


def _bearer(app: FastAPI, key: str) -> httpx.AsyncClient:
    return _client(app, Authorization=f"Bearer {key}")


async def _create(client: httpx.AsyncClient, **body: Any) -> httpx.Response:
    return await client.post(KEYS, json={"name": "ci", **body})


def _sql(database_url: str, statement: str, **params: Any) -> Any:
    engine = create_migration_engine(database_url)
    try:
        with engine.begin() as conn:
            result = conn.execute(text(statement), params)
            return result.all() if result.returns_rows else None
    finally:
        engine.dispose()


@pytest.fixture
async def alice(lifespan: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with _session_client(lifespan, "alice@example.com") as client:
        yield client


# --- creation and listing ----------------------------------------------------------------


async def test_create_returns_plaintext_once_and_stores_only_hash(
    alice: httpx.AsyncClient, clean_database: str
) -> None:
    response = await _create(alice, name="CI deploy")

    assert response.status_code == 201
    assert response.headers["cache-control"] == "no-store"
    data = response.json()["data"]
    key = data["key"]
    assert key.startswith("wgk_")
    assert data["key_prefix"] == key[:12]
    assert data["name"] == "CI deploy"
    assert data["expires_at"] is None
    assert data["last_used_at"] is None
    assert set(data) == {
        "id",
        "name",
        "key_prefix",
        "created_at",
        "expires_at",
        "last_used_at",
        "key",
    }

    ((stored_hash, stored_prefix),) = _sql(
        clean_database, "SELECT key_hash, key_prefix FROM api_keys"
    )
    assert len(bytes(stored_hash)) == 32
    assert key.encode() not in bytes(stored_hash)
    assert stored_prefix == key[:12]


async def test_list_never_reveals_plaintext(alice: httpx.AsyncClient) -> None:
    created = (await _create(alice)).json()["data"]

    response = await alice.get(KEYS)

    assert response.status_code == 200
    (listed,) = response.json()["data"]
    assert listed["id"] == created["id"]
    assert "key" not in listed
    assert created["key"] not in response.text


async def test_expiry_is_set_from_days(alice: httpx.AsyncClient) -> None:
    data = (await _create(alice, expires_in_days=30)).json()["data"]

    expires = datetime.fromisoformat(data["expires_at"])
    created = datetime.fromisoformat(data["created_at"])
    assert expires - created == timedelta(days=30)


async def test_unrevoked_key_limit_is_enforced(alice: httpx.AsyncClient) -> None:
    for i in range(25):
        assert (await _create(alice, name=f"k{i}")).status_code == 201

    response = await _create(alice, name="one too many")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "API_KEY_LIMIT_REACHED"


async def test_revoking_frees_a_slot_under_the_limit(alice: httpx.AsyncClient) -> None:
    ids = [(await _create(alice, name=f"k{i}")).json()["data"]["id"] for i in range(25)]

    assert (await alice.delete(f"{KEYS}/{ids[0]}")).status_code == 200

    assert (await _create(alice, name="replacement")).status_code == 201


# --- Bearer authentication ---------------------------------------------------------------


async def test_bearer_key_authenticates_requests(
    alice: httpx.AsyncClient, lifespan: FastAPI
) -> None:
    key = (await _create(alice)).json()["data"]["key"]

    async with _bearer(lifespan, key) as script:
        response = await script.get("/api/v1/auth/me")

    assert response.status_code == 200
    assert response.json()["data"]["email"] == "alice@example.com"


async def test_bearer_requests_skip_origin_checks(
    alice: httpx.AsyncClient, lifespan: FastAPI
) -> None:
    key = (await _create(alice)).json()["data"]["key"]

    async with _bearer(lifespan, key) as script:
        no_origin = await script.post(PROBE)
        foreign_origin = await script.post(PROBE, headers={"Origin": "https://evil.example"})

    assert no_origin.status_code == 200
    assert foreign_origin.status_code == 200


async def test_cookie_requests_still_require_same_origin(alice: httpx.AsyncClient) -> None:
    response = await alice.post(PROBE, headers={"Origin": "https://evil.example"})

    assert response.status_code == 403
    assert (await alice.post(PROBE)).status_code == 200


async def test_cookie_and_bearer_together_are_rejected(alice: httpx.AsyncClient) -> None:
    key = (await _create(alice)).json()["data"]["key"]

    response = await alice.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {key}"})

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "AMBIGUOUS_CREDENTIALS"


@pytest.mark.parametrize(
    "authorization",
    [
        "Basic dXNlcjpwYXNz",
        "Bearer",
        "Bearer not-a-webhookguard-key",
        "Bearer wgk_" + "A" * 43,
    ],
)
async def test_invalid_authorization_is_rejected(lifespan: FastAPI, authorization: str) -> None:
    async with _client(lifespan, Authorization=authorization) as script:
        response = await script.get("/api/v1/auth/me")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "NOT_AUTHENTICATED"


async def test_invalid_bearer_never_falls_back_to_anything(
    alice: httpx.AsyncClient, lifespan: FastAPI
) -> None:
    async with _bearer(lifespan, "wgk_" + "B" * 43) as script:
        assert (await script.post(PROBE)).status_code == 401


async def test_revoked_key_stops_working(alice: httpx.AsyncClient, lifespan: FastAPI) -> None:
    created = (await _create(alice)).json()["data"]

    assert (await alice.delete(f"{KEYS}/{created['id']}")).status_code == 200

    async with _bearer(lifespan, created["key"]) as script:
        assert (await script.get("/api/v1/auth/me")).status_code == 401
    assert (await alice.get(KEYS)).json()["data"] == []
    assert (await alice.delete(f"{KEYS}/{created['id']}")).status_code == 404


async def test_expired_key_is_rejected(
    alice: httpx.AsyncClient, lifespan: FastAPI, clean_database: str
) -> None:
    key = (await _create(alice, expires_in_days=1)).json()["data"]["key"]
    _sql(
        clean_database,
        "UPDATE api_keys SET created_at = now() - interval '2 days', "
        "expires_at = now() - interval '1 second'",
    )

    async with _bearer(lifespan, key) as script:
        assert (await script.get("/api/v1/auth/me")).status_code == 401


async def test_key_of_inactive_user_is_rejected(
    alice: httpx.AsyncClient, lifespan: FastAPI, clean_database: str
) -> None:
    key = (await _create(alice)).json()["data"]["key"]
    _sql(clean_database, "UPDATE users SET is_active = false")

    async with _bearer(lifespan, key) as script:
        assert (await script.get("/api/v1/auth/me")).status_code == 401


async def test_use_records_last_used_at_with_throttling(
    alice: httpx.AsyncClient, lifespan: FastAPI, clean_database: str
) -> None:
    key = (await _create(alice)).json()["data"]["key"]

    async with _bearer(lifespan, key) as script:
        await script.get("/api/v1/auth/me")
        ((first,),) = _sql(clean_database, "SELECT last_used_at FROM api_keys")
        await script.get("/api/v1/auth/me")
        ((second,),) = _sql(clean_database, "SELECT last_used_at FROM api_keys")

    assert first is not None
    assert first > datetime.now(UTC) - timedelta(minutes=1)
    assert second == first  # within the write interval: no second write


# --- key management is session-only ------------------------------------------------------


async def test_keys_cannot_manage_keys(alice: httpx.AsyncClient, lifespan: FastAPI) -> None:
    created = (await _create(alice)).json()["data"]

    async with _bearer(lifespan, created["key"]) as script:
        responses = [
            await script.post(KEYS, json={"name": "minted"}),
            await script.get(KEYS),
            await script.delete(f"{KEYS}/{created['id']}"),
        ]

    for response in responses:
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "SESSION_REQUIRED"
    assert len((await alice.get(KEYS)).json()["data"]) == 1


async def test_key_management_requires_authentication(lifespan: FastAPI) -> None:
    async with _client(lifespan, Origin=ORIGIN) as anonymous:
        assert (await anonymous.get(KEYS)).status_code == 401
        assert (await _create(anonymous)).status_code == 401


# --- tenant isolation --------------------------------------------------------------------


async def test_users_cannot_see_or_revoke_each_others_keys(
    alice: httpx.AsyncClient, lifespan: FastAPI
) -> None:
    alices_key = (await _create(alice)).json()["data"]

    async with _session_client(lifespan, "bob@example.com") as bob:
        assert (await bob.get(KEYS)).json()["data"] == []
        response = await bob.delete(f"{KEYS}/{alices_key['id']}")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "API_KEY_NOT_FOUND"
    async with _bearer(lifespan, alices_key["key"]) as script:
        assert (await script.get("/api/v1/auth/me")).status_code == 200


async def test_malformed_key_id_is_a_validation_error(alice: httpx.AsyncClient) -> None:
    assert (await alice.delete(f"{KEYS}/not-a-uuid")).status_code == 422


async def test_cross_site_request_with_non_bearer_authorization_changes_nothing(
    alice: httpx.AsyncClient, lifespan: FastAPI
) -> None:
    async with _client(
        lifespan, Origin="https://evil.example", Authorization="Basic dXNlcjpwYXNz"
    ) as attacker:
        assert (await attacker.post(PROBE)).status_code == 401
        assert (await attacker.post(KEYS, json={"name": "x"})).status_code == 401
    assert (await alice.get(KEYS)).json()["data"] == []


@pytest.mark.parametrize("authorization", ["Bearer not-a-key", "Basic dXNlcjpwYXNz", ""])
async def test_unusable_authorization_gets_bearer_challenge(
    lifespan: FastAPI, authorization: str
) -> None:
    async with _client(lifespan, Authorization=authorization) as script:
        response = await script.get("/api/v1/auth/me")

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


async def test_anonymous_cookie_path_has_no_bearer_challenge(lifespan: FastAPI) -> None:
    async with _client(lifespan) as anonymous:
        response = await anonymous.get("/api/v1/auth/me")

    assert response.status_code == 401
    assert "www-authenticate" not in response.headers
