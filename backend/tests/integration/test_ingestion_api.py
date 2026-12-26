"""Public ingestion through the HTTP API (T020/T023, ADR-020)."""

import logging
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.config import AppEnv, Settings
from app.db.engine import create_migration_engine
from app.main import create_app
from app.modules.ingestion import router as ingestion_router
from app.modules.ingestion.request_capture import read_bounded_body

pytestmark = pytest.mark.integration

ORIGIN = "http://localhost:8080"
PASSWORD = "correct horse battery staple"
DEST = "https://receiver.example.com/hooks"
BODY = b'{"id":"evt_1","amount":10}\x00\xff not utf-8'
MAX_BODY = 64


def _settings(database_url: str, redis_url: str, **overrides: Any) -> Settings:
    return Settings(
        app_env=AppEnv.TEST,
        database_url=database_url,
        redis_url=redis_url,
        public_base_url=ORIGIN,
        max_request_size=MAX_BODY,
        max_request_header_count=20,
        max_request_header_bytes=2048,
        **overrides,
    )


@pytest.fixture
async def app(clean_database: str, redis_url: str) -> AsyncIterator[FastAPI]:
    app = create_app(_settings(clean_database, redis_url))
    async with app.router.lifespan_context(app):
        yield app


def _client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN)


async def _endpoint(app: FastAPI, email: str = "a@example.com") -> dict[str, Any]:
    """Register, log in, create an endpoint; returns it with the session client's cookies."""
    async with _client(app) as client:
        client.headers["Origin"] = ORIGIN
        creds = {"email": email, "password": PASSWORD}
        assert (await client.post("/api/v1/auth/register", json=creds)).status_code == 201
        assert (await client.post("/api/v1/auth/login", json=creds)).status_code == 200
        response = await client.post(
            "/api/v1/endpoints", json={"name": "Stripe", "destination_url": DEST}
        )
        assert response.status_code == 201, response.text
        data: dict[str, Any] = response.json()["data"]
        data["cookies"] = dict(client.cookies)
        return data


async def _owner_post(app: FastAPI, endpoint: dict[str, Any], path: str) -> httpx.Response:
    async with _client(app) as client:
        client.headers["Origin"] = ORIGIN
        client.cookies.update(endpoint["cookies"])
        return await client.post(f"/api/v1/endpoints/{endpoint['id']}{path}")


def _capture_path(endpoint: dict[str, Any]) -> str:
    return f"/webhooks/in/{endpoint['capture_token']}"


def _rows(database_url: str, sql: str) -> list[Any]:
    engine = create_migration_engine(database_url)
    try:
        with engine.connect() as conn:
            return list(conn.execute(text(sql)))
    finally:
        engine.dispose()


def _counts(database_url: str) -> tuple[int, int]:
    [(events, outbox)] = _rows(
        database_url, "SELECT (SELECT count(*) FROM webhook_events), (SELECT count(*) FROM outbox)"
    )
    return events, outbox


async def test_capture_stores_exact_request_and_outbox_before_acknowledging(
    app: FastAPI, clean_database: str
) -> None:
    endpoint = await _endpoint(app)

    async with _client(app) as client:
        response = await client.post(
            _capture_path(endpoint) + "?b=2&a=1&a=%20x",
            content=BODY,
            headers=[
                ("Content-Type", "application/json; charset=utf-8"),
                ("Stripe-Signature", "t=1,v1=abc"),
                ("X-Custom", "one"),
                ("X-Custom", "two"),
                ("Authorization", "Basic c2VjcmV0"),
                ("Cookie", "wg_session=nope"),
                ("X-Forwarded-For", "203.0.113.9"),
            ],
        )

    assert response.status_code == 202, response.text
    event_id = uuid.UUID(response.json()["data"]["event_id"])
    [event] = _rows(
        clean_database,
        "SELECT id, user_id, endpoint_id, method, query_string, headers, body, content_type, "
        "status, received_at, created_at FROM webhook_events",
    )
    assert event.id == event_id
    assert str(event.endpoint_id) == endpoint["id"]
    assert event.method == "POST"
    assert event.query_string == "b=2&a=1&a=%20x"
    assert bytes(event.body) == BODY
    assert event.content_type == "application/json; charset=utf-8"
    assert event.status == "pending"
    assert event.received_at <= event.created_at
    names = [name for name, _ in event.headers]
    assert ["stripe-signature", "t=1,v1=abc"] in event.headers
    assert [v for n, v in event.headers if n == "x-custom"] == ["one", "two"]
    assert not {"authorization", "cookie", "x-forwarded-for", "host", "content-length"} & set(names)

    [outbox] = _rows(clean_database, "SELECT event_id, user_id, published_at FROM outbox")
    assert (outbox.event_id, outbox.user_id, outbox.published_at) == (event_id, event.user_id, None)


async def test_empty_body_is_captured(app: FastAPI, clean_database: str) -> None:
    endpoint = await _endpoint(app)
    async with _client(app) as client:
        response = await client.post(_capture_path(endpoint))
    assert response.status_code == 202
    [(body, content_type)] = _rows(clean_database, "SELECT body, content_type FROM webhook_events")
    assert (bytes(body), content_type) == (b"", None)


@pytest.mark.parametrize(
    "token",
    ["wgc_" + "A" * 43, "wgc_short", "not-a-token", "wgc_" + "A" * 43 + "x"],
)
async def test_unknown_and_malformed_tokens_are_not_found(
    app: FastAPI, clean_database: str, token: str
) -> None:
    async with _client(app) as client:
        response = await client.post(f"/webhooks/in/{token}", content=b"{}")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "CAPTURE_NOT_FOUND"
    assert _counts(clean_database) == (0, 0)


async def test_deleted_rotated_and_deactivated_tokens_are_indistinguishable(
    app: FastAPI, clean_database: str
) -> None:
    unknown_token = "wgc_" + "B" * 43
    async with _client(app) as client:
        reference = await client.post(f"/webhooks/in/{unknown_token}")

    rotated = await _endpoint(app, "rotated@example.com")
    response = await _owner_post(app, rotated, "/rotate-token")
    assert response.status_code == 200
    new_token = response.json()["data"]["capture_token"]

    deleted = await _endpoint(app, "deleted@example.com")
    async with _client(app) as client:
        client.headers["Origin"] = ORIGIN
        client.cookies.update(deleted["cookies"])
        assert (await client.delete(f"/api/v1/endpoints/{deleted['id']}")).status_code == 200

    deactivated = await _endpoint(app, "deactivated@example.com")
    engine = create_migration_engine(clean_database)
    try:
        with engine.begin() as conn:
            conn.execute(
                text("UPDATE users SET is_active = false WHERE email = 'deactivated@example.com'")
            )
    finally:
        engine.dispose()

    async with _client(app) as client:
        for endpoint in (rotated, deleted, deactivated):
            response = await client.post(_capture_path(endpoint), content=b"{}")
            assert response.status_code == 404
            assert response.json() == reference.json()
            assert response.headers.get("retry-after") is None
        assert (await client.post(f"/webhooks/in/{new_token}")).status_code == 202
    assert _counts(clean_database) == (1, 1)


async def test_paused_endpoint_answers_503_with_retry_after_until_resumed(
    app: FastAPI, clean_database: str
) -> None:
    endpoint = await _endpoint(app)
    assert (await _owner_post(app, endpoint, "/pause")).status_code == 200

    async with _client(app) as client:
        response = await client.post(_capture_path(endpoint), content=b"{}")
    assert response.status_code == 503
    assert response.headers["retry-after"] == "60"
    assert response.json()["error"]["code"] == "ENDPOINT_PAUSED"
    assert _counts(clean_database) == (0, 0)

    assert (await _owner_post(app, endpoint, "/resume")).status_code == 200
    async with _client(app) as client:
        assert (await client.post(_capture_path(endpoint), content=b"{}")).status_code == 202
    assert _counts(clean_database) == (1, 1)


async def test_body_over_the_limit_is_rejected(app: FastAPI, clean_database: str) -> None:
    endpoint = await _endpoint(app)
    async with _client(app) as client:
        at_limit = await client.post(_capture_path(endpoint), content=b"x" * MAX_BODY)
        declared = await client.post(_capture_path(endpoint), content=b"x" * (MAX_BODY + 1))

        async def chunked() -> AsyncIterator[bytes]:
            yield b"x" * MAX_BODY
            yield b"y"

        streamed = await client.post(_capture_path(endpoint), content=chunked())

    assert at_limit.status_code == 202
    for response in (declared, streamed):
        assert response.status_code == 413
        assert response.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"
    assert _counts(clean_database) == (1, 1)


async def test_too_many_or_too_large_headers_are_rejected(
    app: FastAPI, clean_database: str
) -> None:
    endpoint = await _endpoint(app)
    async with _client(app) as client:
        many = await client.post(
            _capture_path(endpoint), headers=[(f"x-h{i}", "1") for i in range(25)]
        )
        large = await client.post(_capture_path(endpoint), headers={"x-big": "v" * 2100})
    for response in (many, large):
        assert response.status_code == 431
        assert response.json()["error"]["code"] == "HEADERS_TOO_LARGE"
    assert _counts(clean_database) == (0, 0)


async def test_only_post_is_accepted(app: FastAPI) -> None:
    endpoint = await _endpoint(app)
    async with _client(app) as client:
        for method in ("GET", "PUT", "PATCH", "DELETE"):
            response = await client.request(method, _capture_path(endpoint))
            assert response.status_code == 405


async def test_ingestion_does_not_depend_on_redis(clean_database: str) -> None:
    app = create_app(_settings(clean_database, "redis://127.0.0.1:1/0"))
    async with app.router.lifespan_context(app):
        endpoint = await _endpoint(app)
        async with _client(app) as client:
            response = await client.post(_capture_path(endpoint), content=b"{}")
    assert response.status_code == 202
    assert _counts(clean_database) == (1, 1)


async def test_capture_needs_no_credentials_and_ignores_session_cookies(
    app: FastAPI, clean_database: str
) -> None:
    """Providers send no Origin or credentials; a cross-site cookie request changes nothing
    beyond the capture itself (no CSRF surface: the route has no ambient authority)."""
    endpoint = await _endpoint(app)
    async with _client(app) as client:
        client.cookies.update(endpoint["cookies"])
        client.headers["Origin"] = "https://evil.example"
        response = await client.post(_capture_path(endpoint), content=b"{}")
    assert response.status_code == 202
    [(headers,)] = _rows(clean_database, "SELECT headers FROM webhook_events")
    assert "cookie" not in {name for name, _ in headers}


async def test_failed_commit_is_never_acknowledged(
    app: FastAPI, clean_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    endpoint = await _endpoint(app)

    async def lost_connection(self: AsyncSession) -> None:
        raise ConnectionResetError("connection lost before commit")

    monkeypatch.setattr(AsyncSession, "commit", lost_connection)
    async with _client(app) as client:
        response = await client.post(_capture_path(endpoint), content=b"{}")

    assert response.status_code == 500
    assert response.json() == {
        "success": False,
        "error": {"code": "INTERNAL_ERROR", "message": "An internal error occurred."},
    }
    assert _counts(clean_database) == (0, 0)


async def test_no_database_connection_is_held_while_the_body_is_read(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    endpoint = await _endpoint(app)
    pool = app.state.db_engine.pool
    checked_out_during_read: list[int] = []

    async def observed(*args: Any, **kwargs: Any) -> bytes:
        checked_out_during_read.append(pool.checkedout())
        return await read_bounded_body(*args, **kwargs)

    monkeypatch.setattr(ingestion_router, "read_bounded_body", observed)
    async with _client(app) as client:
        response = await client.post(_capture_path(endpoint), content=b"{}")

    assert response.status_code == 202
    assert checked_out_during_read == [0]


async def test_malformed_content_length_is_rejected_by_the_app(app: FastAPI) -> None:
    """Servers normally reject this first; the app must still answer 400, never 500."""
    endpoint = await _endpoint(app)
    transport = httpx.ASGITransport(app=app)
    request = httpx.Request(
        "POST", f"{ORIGIN}{_capture_path(endpoint)}", headers={"content-length": "1e3"}
    )
    response = await transport.handle_async_request(request)
    assert response.status_code == 400


async def test_log_joins_the_request_to_its_event_without_the_token(
    app: FastAPI, caplog: pytest.LogCaptureFixture
) -> None:
    endpoint = await _endpoint(app)
    caplog.set_level(logging.INFO, logger="app")

    async with _client(app) as client:
        response = await client.post(_capture_path(endpoint), content=b"body-zz9")

    [captured] = [record for record in caplog.records if record.message == "event_captured"]
    assert vars(captured)["event_id"] == response.json()["data"]["event_id"]
    assert vars(captured)["duplicate"] is False
    [request] = [record for record in caplog.records if record.message == "http_request"]
    assert vars(request)["route"] == "/webhooks/in/{token}"
    logged = " ".join(str(vars(record)) for record in caplog.records)
    assert endpoint["capture_token"] not in logged
    assert "zz9" not in logged
