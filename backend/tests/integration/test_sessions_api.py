"""Seeing and ending the other sessions of an account (T015, ADR-054)."""

import asyncio
import contextlib
from collections.abc import AsyncIterator, Coroutine
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

import httpx
import pytest
from sqlalchemy import Connection, text
from sqlalchemy.exc import IntegrityError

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

    async def sign_in(self, email: str = "a@example.com", **options: bool) -> httpx.AsyncClient:
        client = await self.client(Origin=ORIGIN)
        body = {"email": email, "password": "correct horse battery staple"}
        await client.post("/api/v1/auth/register", json=body)  # refused if it exists
        login = await client.post("/api/v1/auth/login", json=body | options)
        assert login.status_code == 200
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
    assert [s["current"] for s in sessions] == [True, False]
    assert set(sessions[0]) == {"created_at", "last_seen_at", "current"}
    assert [s["current"] for s in (await other.get(SESSIONS)).json()["data"]] == [False, True]
    # The most recently used first, not the newest.
    _sql(
        clean_database,
        "UPDATE user_sessions SET last_seen_at = last_seen_at - interval '10 seconds'"
        " WHERE created_at = (SELECT max(s.created_at) FROM user_sessions s"
        " JOIN users u ON u.id = s.user_id WHERE u.email = 'a@example.com')",
    )
    assert [s["current"] for s in (await this.get(SESSIONS)).json()["data"]] == [False, True]


async def test_ends_all_others_of_this_account_only(
    browsers: Browsers, clean_database: str
) -> None:
    stranger = await browsers.sign_in("someone-else@example.com")
    # Neither is counted. The idle one is revoked all the same: a request that arrived just before
    # could still prolong it.
    for change in ("last_seen_at = now() - interval '1 day'", "expires_at = now()"):
        await browsers.sign_in()
        _sql(
            clean_database,
            f"UPDATE user_sessions SET {change} WHERE created_at ="  # noqa: S608
            " (SELECT max(created_at) FROM user_sessions)",
        )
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
    assert [tuple(r) for r in records] == [("a@example.com", True)] * 3


async def test_sessions_that_end_each_other_leave_exactly_one(browsers: Browsers) -> None:
    clients = [await browsers.sign_in() for _ in range(6)]

    answers = await asyncio.gather(*(c.post(END_OTHERS) for c in clients))

    assert sorted(a.status_code for a in answers) == [200, 401, 401, 401, 401, 401]
    winner = next(c for c, a in zip(clients, answers, strict=True) if a.status_code == 200)
    assert [c for c in clients if (await c.get(ME)).status_code == 200] == [winner]


async def _until_it_waits(
    task: "asyncio.Task[httpx.Response]", holder: Connection, watcher: Connection
) -> None:
    """Until something waits for a lock of ``holder``."""
    pid = holder.execute(text("SELECT pg_backend_pid()")).scalar_one()
    waiting = text("SELECT count(*) FROM pg_stat_activity WHERE :pid = ANY(pg_blocking_pids(pid))")
    async with asyncio.timeout(10):
        while not watcher.execute(waiting, {"pid": pid}).scalar_one():
            watcher.rollback()  # a transaction sees one state of pg_stat_activity
            assert not task.done(), "it did not wait"
            await asyncio.sleep(0.02)


@asynccontextmanager
async def _behind_account_lock(
    database_url: str, request: Coroutine[Any, Any, httpx.Response]
) -> AsyncIterator[tuple[Connection, "asyncio.Task[httpx.Response]"]]:
    """A request that waits for a lock on the account, which the connection holds."""
    engine = create_migration_engine(database_url)
    task = asyncio.create_task(request)
    try:
        with engine.connect() as conn, engine.connect() as watcher:
            conn.execute(text("SELECT 1 FROM users FOR NO KEY UPDATE"))
            await _until_it_waits(task, conn, watcher)
            yield conn, task
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        engine.dispose()


async def test_a_session_that_ends_while_it_waits_ends_no_others(
    browsers: Browsers, clean_database: str
) -> None:
    other, this = [await browsers.sign_in() for _ in range(2)]
    async with _behind_account_lock(clean_database, this.post(END_OTHERS)) as (conn, answer):
        conn.execute(
            text(
                "UPDATE user_sessions SET revoked_at = now()"
                " WHERE created_at = (SELECT max(created_at) FROM user_sessions)"
            )
        )
        conn.commit()
        assert (await answer).status_code == 401
    assert (await other.get(ME)).status_code == 200


async def test_does_not_wait_for_long(browsers: Browsers, clean_database: str) -> None:
    other, this = [await browsers.sign_in() for _ in range(2)]
    async with _behind_account_lock(clean_database, this.post(END_OTHERS)) as (_, answer):
        response = await asyncio.wait_for(answer, timeout=8)
    assert (response.status_code, response.json()["error"]["code"]) == (503, "SERVICE_BUSY")
    assert response.headers["Retry-After"] == "1"
    assert (await other.get(ME)).status_code == 200


async def test_no_session_ends_without_its_audit_record(
    browsers: Browsers, clean_database: str
) -> None:
    other, this = [await browsers.sign_in() for _ in range(2)]
    _sql(
        clean_database,
        "ALTER TABLE audit_logs ADD CONSTRAINT refuse_for_test"
        " CHECK (action <> 'session.revoked') NOT VALID",
    )
    try:
        with contextlib.suppress(IntegrityError):  # the test transport passes errors on
            assert (await this.post(END_OTHERS)).status_code == 500
    finally:
        _sql(clean_database, "ALTER TABLE audit_logs DROP CONSTRAINT refuse_for_test")
    assert (await other.get(ME)).status_code == 200


async def test_signing_in_can_end_all_others(browsers: Browsers, clean_database: str) -> None:
    stranger = await browsers.sign_in("someone-else@example.com")
    stolen = await browsers.sign_in()
    untouched = await browsers.sign_in()
    assert (await stolen.get(ME)).status_code == 200  # an ordinary login ends nothing

    this = await browsers.sign_in(end_other_sessions=True)

    assert (await stolen.post(END_OTHERS)).status_code == 401
    assert (await untouched.get(ME)).status_code == 401
    assert [(await c.get(ME)).status_code for c in (this, stranger)] == [200, 200]
    revoked = "SELECT count(*) FROM audit_logs WHERE action = 'session.revoked'"
    assert _sql(clean_database, revoked)[0][0] == 2


async def test_a_wrong_password_ends_nothing(browsers: Browsers) -> None:
    this = await browsers.sign_in()
    guesser = await browsers.client(Origin=ORIGIN)
    body = {"email": "a@example.com", "password": "wrong", "end_other_sessions": True}
    assert (await guesser.post("/api/v1/auth/login", json=body)).status_code == 401
    assert (await this.get(ME)).status_code == 200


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


async def test_two_logins_that_end_each_others_sessions_do_not_fail(
    browsers: Browsers, clean_database: str
) -> None:
    """Signing in to A with a cookie of B, while a login does the opposite."""
    other = await browsers.sign_in("b@example.com")
    await browsers.sign_in("a@example.com")
    body = {
        "email": "a@example.com",
        "password": "correct horse battery staple",
        "end_other_sessions": True,
    }
    lock_session = text(
        "SELECT 1 FROM user_sessions WHERE user_id = (SELECT id FROM users WHERE email = :email)"
        " FOR UPDATE"
    )
    engine = create_migration_engine(clean_database)
    try:
        with engine.connect() as conn, engine.connect() as watcher:
            # The login gives up: it detects the deadlock, or its wait ends.
            conn.execute(text("SET LOCAL deadlock_timeout = '60s'"))
            conn.execute(lock_session, {"email": "a@example.com"})
            login = asyncio.create_task(other.post("/api/v1/auth/login", json=body))
            await _until_it_waits(login, conn, watcher)
            await asyncio.to_thread(conn.execute, lock_session, {"email": "b@example.com"})
            answer = await login
    finally:
        engine.dispose()

    assert (answer.status_code, answer.json()["error"]["code"]) == (503, "SERVICE_BUSY")
    assert (await other.get(ME)).status_code == 200  # still signed in


@pytest.mark.parametrize(
    ("path", "body"),
    [
        (END_OTHERS, None),
        (
            "/api/v1/auth/password",
            {
                "current_password": "correct horse battery staple",
                "new_password": "another horse battery staple",
            },
        ),
    ],
)
async def test_a_session_that_stays_locked_is_no_server_error(
    browsers: Browsers, clean_database: str, path: str, body: dict[str, str] | None
) -> None:
    this, _ = [await browsers.sign_in() for _ in range(2)]
    engine = create_migration_engine(clean_database)
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1 FROM user_sessions FOR UPDATE"))
            answer = await this.post(path, json=body)
    finally:
        engine.dispose()

    assert (answer.status_code, answer.json()["error"]["code"]) == (503, "SERVICE_BUSY")
    assert (await this.get(ME)).status_code == 200
