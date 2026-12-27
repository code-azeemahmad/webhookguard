"""Seeing and ending the other sessions of an account (T015, ADR-054)."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from app.common.config import AppEnv, Settings
from app.db.engine import create_migration_engine
from app.main import create_app

pytestmark = pytest.mark.integration

ORIGIN = "http://localhost:8080"
SESSIONS = "/api/v1/auth/sessions"
END_OTHERS = "/api/v1/auth/sessions/end-others"
ME = "/api/v1/auth/me"


class Browsers:
    """Opens browsers that are signed in to an account."""

    def __init__(self, transport: httpx.ASGITransport, stack: AsyncExitStack[Any]) -> None:
        self._transport = transport
        self._stack = stack

    async def client(self, **headers: str) -> httpx.AsyncClient:
        return await self._stack.enter_async_context(
            httpx.AsyncClient(transport=self._transport, base_url=ORIGIN, headers=headers)
        )

    async def sign_in(self, email: str = "a@example.com") -> httpx.AsyncClient:
        client = await self.client(Origin=ORIGIN)
        body = {"email": email, "password": "correct horse battery staple"}
        await client.post("/api/v1/auth/register", json=body)  # refused if it exists
        assert (await client.post("/api/v1/auth/login", json=body)).status_code == 200
        return client


@pytest.fixture
async def browsers(clean_database: str, redis_url: str) -> AsyncIterator[Browsers]:
    app = create_app(
        Settings(
            app_env=AppEnv.TEST,
            database_url=clean_database,
            redis_url=redis_url,
            public_base_url=ORIGIN,
        )
    )
    async with app.router.lifespan_context(app), AsyncExitStack[Any]() as stack:
        yield Browsers(httpx.ASGITransport(app=app), stack)


def _sql(database_url: str, statement: str) -> list[Any]:
    engine = create_migration_engine(database_url)
    try:
        with engine.begin() as conn:
            result = conn.execute(text(statement))
            return list(result.all()) if result.returns_rows else []
    finally:
        engine.dispose()


async def test_lists_the_sessions_that_are_still_open(
    browsers: Browsers, clean_database: str
) -> None:
    idle, expired, signed_out = [await browsers.sign_in() for _ in range(3)]
    _sql(
        clean_database,
        "UPDATE user_sessions SET last_seen_at = now() - interval '1 day'"
        " WHERE created_at = (SELECT min(created_at) FROM user_sessions)",
    )
    _sql(
        clean_database,
        "UPDATE user_sessions SET expires_at = now() WHERE created_at ="
        " (SELECT created_at FROM user_sessions ORDER BY created_at OFFSET 1 LIMIT 1)",
    )
    await signed_out.post("/api/v1/auth/logout")
    assert [(await c.get(ME)).status_code for c in (idle, expired, signed_out)] == [401] * 3
    other = await browsers.sign_in()
    this = await browsers.sign_in()
    await browsers.sign_in("someone-else@example.com")

    response = await this.get(SESSIONS)

    assert response.headers["Cache-Control"] == "no-store"
    sessions = response.json()["data"]
    assert [s["current"] for s in sessions] == [True, False]  # the latest first
    assert set(sessions[0]) == {"created_at", "last_seen_at", "current"}
    assert [s["current"] for s in (await other.get(SESSIONS)).json()["data"]] == [False, True]


async def test_ends_all_others_of_this_account_only(
    browsers: Browsers, clean_database: str
) -> None:
    stranger = await browsers.sign_in("someone-else@example.com")
    others = [await browsers.sign_in() for _ in range(2)]
    this = await browsers.sign_in()

    response = await this.post(END_OTHERS)

    assert (response.status_code, response.json()["data"]) == (200, {"ended": 2})
    assert [(await c.get(ME)).status_code for c in others] == [401, 401]
    assert [(await c.get(ME)).status_code for c in (this, stranger)] == [200, 200]
    # Each is recorded for the account, once.
    assert (await this.post(END_OTHERS)).json()["data"] == {"ended": 0}
    records = _sql(
        clean_database,
        "SELECT u.email, s.revoked_at IS NOT NULL FROM audit_logs a"
        " JOIN user_sessions s ON s.id = a.resource_id JOIN users u ON u.id = a.user_id"
        " AND u.id = s.user_id WHERE a.action = 'session.revoked'",
    )
    assert [tuple(r) for r in records] == [("a@example.com", True)] * 2


async def test_sessions_that_end_each_other_leave_exactly_one(browsers: Browsers) -> None:
    clients = [await browsers.sign_in() for _ in range(6)]

    answers = await asyncio.gather(*(c.post(END_OTHERS) for c in clients))

    assert sorted(a.status_code for a in answers) == [200, 401, 401, 401, 401, 401]
    winner = next(c for c, a in zip(clients, answers, strict=True) if a.status_code == 200)
    assert [c for c in clients if (await c.get(ME)).status_code == 200] == [winner]


async def test_an_api_key_can_neither_see_nor_end_sessions(browsers: Browsers) -> None:
    this = await browsers.sign_in()
    key = (await this.post("/api/v1/api-keys", json={"name": "k"})).json()["data"]["key"]
    script = await browsers.client(Authorization=f"Bearer {key}")

    for answer in (await script.get(SESSIONS), await script.post(END_OTHERS)):
        assert (answer.status_code, answer.json()["error"]["code"]) == (403, "SESSION_REQUIRED")
    assert (await this.get(ME)).status_code == 200


async def test_another_site_cannot_end_sessions(browsers: Browsers) -> None:
    other, this = [await browsers.sign_in() for _ in range(2)]
    answer = await this.post(END_OTHERS, headers={"Origin": "https://evil.example"})
    assert answer.status_code == 403
    assert (await other.get(ME)).status_code == 200
