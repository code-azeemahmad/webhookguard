"""Endpoint routes through the HTTP API (T014, ADR-018, ADR-019)."""

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import event, text

from app.common.config import AppEnv, Settings
from app.db.engine import create_migration_engine
from app.main import create_app
from app.modules.endpoints import service as endpoint_service

pytestmark = pytest.mark.integration

ORIGIN = "http://localhost:8080"
PASSWORD = "correct horse battery staple"
ENDPOINTS = "/api/v1/endpoints"
DEST = "https://receiver.example.com/hooks?token=s3cr3t"


@pytest.fixture
async def app(clean_database: str, redis_url: str) -> AsyncIterator[FastAPI]:
    app = create_app(
        Settings(
            app_env=AppEnv.TEST,
            database_url=clean_database,
            redis_url=redis_url,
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
async def _owner(app: FastAPI, email: str = "a@example.com") -> AsyncIterator[httpx.AsyncClient]:
    async with _client(app, Origin=ORIGIN) as client:
        creds = {"email": email, "password": PASSWORD}
        assert (await client.post("/api/v1/auth/register", json=creds)).status_code == 201
        assert (await client.post("/api/v1/auth/login", json=creds)).status_code == 200
        yield client


async def _create(client: httpx.AsyncClient, **overrides: Any) -> dict[str, Any]:
    response = await client.post(
        ENDPOINTS, json={"name": "Stripe", "destination_url": DEST, **overrides}
    )
    assert response.status_code == 201, response.text
    data: dict[str, Any] = response.json()["data"]
    return data


def _audit_rows(database_url: str) -> list[tuple[str, str, uuid.UUID | None, str | None]]:
    engine = create_migration_engine(database_url)
    try:
        with engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT action, actor_type, actor_api_key_id, actor_api_key_prefix "
                    "FROM audit_logs WHERE action NOT LIKE 'session.%' "
                    "ORDER BY created_at, action"
                )
            )
            return [(r[0], r[1], r[2], r[3]) for r in rows]
    finally:
        engine.dispose()


async def test_create_returns_capture_url_once_and_reads_never_include_it(app: FastAPI) -> None:
    async with _owner(app) as owner:
        response = await owner.post(ENDPOINTS, json={"name": "Stripe", "destination_url": DEST})
        assert response.status_code == 201
        assert response.headers["cache-control"] == "no-store"
        created = response.json()["data"]
        token = created["capture_token"]
        assert created["capture_url"] == f"{ORIGIN}/webhooks/in/{token}"
        assert created["status"] == "active"
        assert (created["max_attempts"], created["timeout_seconds"]) == (12, 10)

        listed = (await owner.get(ENDPOINTS)).json()["data"]
        fetched = await owner.get(f"{ENDPOINTS}/{created['id']}")

    assert fetched.headers["cache-control"] == "no-store"
    body = fetched.json()["data"]
    assert [e["id"] for e in listed] == [created["id"]]
    for view in (listed[0], body):
        assert token not in str(view)
        assert "capture_url" not in view and "capture_token_hash" not in view
        assert view["capture_token_prefix"] == token[:12]
        assert view["destination_url"] == DEST


async def test_full_lifecycle_through_the_api(app: FastAPI) -> None:
    async with _owner(app) as owner:
        created = await _create(owner)
        url = f"{ENDPOINTS}/{created['id']}"

        patched = await owner.patch(url, json={"name": "Live", "timeout_seconds": 20})
        assert patched.status_code == 200
        assert (patched.json()["data"]["name"], patched.json()["data"]["timeout_seconds"]) == (
            "Live",
            20,
        )

        paused = await owner.post(f"{url}/pause")
        assert (paused.status_code, paused.json()["data"]["status"]) == (200, "paused")
        resumed = await owner.post(f"{url}/resume")
        assert (resumed.status_code, resumed.json()["data"]["status"]) == (200, "active")

        rotated = await owner.post(f"{url}/rotate-token")
        assert rotated.status_code == 200
        assert rotated.headers["cache-control"] == "no-store"
        new_token = rotated.json()["data"]["capture_token"]
        assert new_token != created["capture_token"]
        assert rotated.json()["data"]["capture_url"].endswith(new_token)

        deleted = await owner.delete(url)
        assert deleted.status_code == 200 and deleted.json() == {"success": True, "data": None}
        gone = await owner.get(url)
        assert gone.status_code == 404
        assert gone.json()["error"]["code"] == "ENDPOINT_NOT_FOUND"
        assert (await owner.get(ENDPOINTS)).json()["data"] == []


async def test_api_keys_can_manage_endpoints_and_are_recorded_as_actor(
    app: FastAPI, clean_database: str
) -> None:
    async with _owner(app) as owner:
        key = (await owner.post("/api/v1/api-keys", json={"name": "ci"})).json()["data"]
        async with _client(app, Authorization=f"Bearer {key['key']}") as bearer:
            created = await _create(bearer)
            paused = await bearer.post(f"{ENDPOINTS}/{created['id']}/pause")
            assert paused.status_code == 200
            url = f"{ENDPOINTS}/{created['id']}"
            moved = {"destination_url": "https://evil.example.com/h"}
            refused = await bearer.patch(url, json=moved)
            assert refused.status_code == 403
            assert refused.json()["error"]["code"] == "SESSION_REQUIRED"
            # Otherwise a leaked key could learn a capture URL and have its own events delivered.
            refused = await bearer.post(f"{url}/rotate-token")
            assert refused.status_code == 403
            assert refused.json()["error"]["code"] == "SESSION_REQUIRED"
            assert (await bearer.post(f"{url}/resume")).status_code == 200
        captured = await owner.post(f"/webhooks/in/{created['capture_token']}", content=b"{}")
        assert captured.status_code == 202  # the refused rotation left the token alone
        assert (await owner.patch(url, json=moved)).status_code == 200

    rows = _audit_rows(clean_database)
    key_id, prefix = uuid.UUID(key["id"]), key["key_prefix"]
    assert ("endpoint.created", "api_key", key_id, prefix) in rows
    assert ("endpoint.paused", "api_key", key_id, prefix) in rows
    assert ("api_key.created", "session", None, None) in rows


@pytest.mark.parametrize(
    ("method", "suffix", "body"),
    [
        ("GET", "", None),
        ("PATCH", "", {"name": "x"}),
        ("DELETE", "", None),
        ("POST", "/pause", None),
        ("POST", "/resume", None),
        ("POST", "/rotate-token", None),
    ],
)
async def test_unknown_endpoint_is_404(
    app: FastAPI, method: str, suffix: str, body: dict[str, Any] | None
) -> None:
    async with _owner(app) as owner:
        response = await owner.request(method, f"{ENDPOINTS}/{uuid.uuid4()}{suffix}", json=body)

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "ENDPOINT_NOT_FOUND"


@pytest.mark.parametrize(
    "body",
    [
        {"name": "x", "destination_url": "https://10.0.0.1/h?token=s3cr3t"},
        {"name": "x", "destination_url": "http://example.com/h?token=s3cr3t"},
        {"name": "x", "destination_url": DEST, "max_attempts": 21},
        {"name": "x", "destination_url": DEST, "user_id": str(uuid.uuid4())},
    ],
)
async def test_invalid_create_is_422_without_echoing_input(
    app: FastAPI, body: dict[str, Any]
) -> None:
    async with _owner(app) as owner:
        response = await owner.post(ENDPOINTS, json=body)

    assert response.status_code == 422
    assert "s3cr3t" not in response.text


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"name": None},
        {"capture_token_hash": "00"},
        {"destination_url": "https://192.168.0.1/h?token=s3cr3t"},
    ],
)
async def test_invalid_patch_is_422_without_echoing_input(
    app: FastAPI, body: dict[str, Any]
) -> None:
    async with _owner(app) as owner:
        created = await _create(owner)
        response = await owner.patch(f"{ENDPOINTS}/{created['id']}", json=body)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert "s3cr3t" not in response.text and "192.168" not in response.text


async def test_repeated_pause_is_idempotent_and_audited_once(
    app: FastAPI, clean_database: str
) -> None:
    async with _owner(app) as owner:
        created = await _create(owner)
        first = await owner.post(f"{ENDPOINTS}/{created['id']}/pause")
        second = await owner.post(f"{ENDPOINTS}/{created['id']}/pause")

    assert (first.status_code, second.status_code) == (200, 200)
    assert first.json()["data"]["paused_at"] == second.json()["data"]["paused_at"]
    assert [r[0] for r in _audit_rows(clean_database)].count("endpoint.paused") == 1


async def test_endpoint_limit_is_409(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(endpoint_service, "MAX_ENDPOINTS_PER_USER", 1)
    async with _owner(app) as owner:
        await _create(owner)
        response = await owner.post(ENDPOINTS, json={"name": "two", "destination_url": DEST})

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "ENDPOINT_LIMIT_REACHED"


async def test_requires_authentication_and_same_origin_for_cookie_writes(app: FastAPI) -> None:
    async with _client(app) as anonymous:
        assert (await anonymous.get(ENDPOINTS)).status_code == 401

    async with _owner(app) as owner:
        created = await _create(owner)
        cross_site = await owner.post(
            f"{ENDPOINTS}/{created['id']}/pause", headers={"Origin": "https://evil.example"}
        )
        assert cross_site.status_code == 403
        view = (await owner.get(f"{ENDPOINTS}/{created['id']}")).json()["data"]
        assert view["status"] == "active"


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("PATCH", "", {"name": "Live"}),
        ("POST", "/pause", None),
        ("POST", "/resume", None),
        ("POST", "/rotate-token", None),
    ],
)
async def test_nothing_can_fail_after_a_change_is_committed(
    app: FastAPI, method: str, path: str, body: dict[str, str] | None
) -> None:
    # A query after the commit needs a connection again. If none is free, the answer is an error,
    # although the change was made: a new capture token, shown only once, would be lost.
    async with _owner(app) as owner:
        url = f"{ENDPOINTS}/{(await _create(owner))['id']}"
        if path == "/resume":
            assert (await owner.post(f"{url}/pause")).status_code == 200
        steps: list[str] = []
        engine = app.state.db_engine.sync_engine
        event.listen(engine, "before_cursor_execute", lambda *args: steps.append(args[2]))
        event.listen(engine, "commit", lambda _: steps.append("COMMIT"))

        response = await owner.request(method, url + path, json=body)

    assert response.status_code == 200, response.text
    assert any("UPDATE webhook_endpoints" in step for step in steps)
    assert steps[-1] == "COMMIT"
