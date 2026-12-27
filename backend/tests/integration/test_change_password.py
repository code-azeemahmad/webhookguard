"""Changing the password (T070, ADR-055)."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from app.common import rate_limits
from app.common.config import AppEnv, Settings
from app.common.rate_limits import Window
from app.db.engine import create_migration_engine
from app.main import create_app
from app.modules.auth import passwords

pytestmark = pytest.mark.integration

ORIGIN = "http://localhost:8080"
URL = "/api/v1/auth/password"
ME = "/api/v1/auth/me"
LOGIN = "/api/v1/auth/login"
EMAIL = "a@example.com"
OLD = "correct horse battery staple"
NEW = "another long password"
CHANGE = {"current_password": OLD, "new_password": NEW}


class Site:
    def __init__(self, transport: httpx.ASGITransport, stack: AsyncExitStack[Any]) -> None:
        self._transport = transport
        self._stack = stack

    async def client(self, **headers: str) -> httpx.AsyncClient:
        return await self._stack.enter_async_context(
            httpx.AsyncClient(transport=self._transport, base_url=ORIGIN, headers=headers)
        )

    async def login(self, password: str, email: str = EMAIL) -> tuple[httpx.AsyncClient, int]:
        client = await self.client(Origin=ORIGIN)
        answer = await client.post(LOGIN, json={"email": email, "password": password})
        return client, answer.status_code

    async def sign_in(self, email: str = EMAIL) -> httpx.AsyncClient:
        client = await self.client(Origin=ORIGIN)
        await client.post("/api/v1/auth/register", json={"email": email, "password": OLD})
        client, status = await self.login(OLD, email)
        assert status == 200
        return client


@pytest.fixture
async def site(
    clean_database: str, redis_url: str, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Site]:
    monkeypatch.setattr(rate_limits, "REDIS_TIMEOUT_SECONDS", 10)  # on a busy machine
    app = create_app(
        Settings(
            app_env=AppEnv.TEST,
            database_url=clean_database,
            redis_url=redis_url,
            public_base_url=ORIGIN,
        )
    )
    async with app.router.lifespan_context(app), AsyncExitStack[Any]() as stack:
        yield Site(httpx.ASGITransport(app=app), stack)


def _attributes(response: httpx.Response) -> list[str]:
    """Of the session cookie: everything but its value."""
    name_and_value, *rest = response.headers["Set-Cookie"].split("; ")
    return [name_and_value.split("=")[0], *sorted(rest)]


def _rows(database_url: str, query: str) -> list[tuple[Any, ...]]:
    engine = create_migration_engine(database_url)
    try:
        with engine.connect() as conn:
            return [tuple(row) for row in conn.execute(text(query))]
    finally:
        engine.dispose()


async def test_changes_the_password_and_ends_every_older_session(
    site: Site, clean_database: str
) -> None:
    stranger = await site.sign_in("someone-else@example.com")
    other = await site.sign_in()
    this = await site.sign_in()
    # A thief has the cookie of this very browser.
    thief = await site.client(
        Origin=ORIGIN, Cookie="; ".join(f"{k}={v}" for k, v in this.cookies.items())
    )
    assert (await thief.get(ME)).status_code == 200

    answer = await this.post(URL, json=CHANGE)

    assert (answer.status_code, answer.json()["data"]) == (200, None)
    assert answer.headers["Cache-Control"] == "no-store"
    login = await this.post(LOGIN, json={"email": EMAIL, "password": NEW})
    assert _attributes(answer) == _attributes(login)
    assert [(await c.get(ME)).status_code for c in (other, thief)] == [401, 401]
    assert [(await c.get(ME)).status_code for c in (this, stranger)] == [200, 200]
    assert (await site.login(OLD))[1] == 401
    assert (await site.login(NEW))[1] == 200
    records = _rows(
        clean_database,
        "SELECT a.action, count(*) FROM audit_logs a JOIN users u ON u.id = a.user_id"
        " WHERE u.email = 'a@example.com' GROUP BY 1",
    )
    assert dict(records) == {
        "user.password_changed": 1,
        "session.revoked": 3,  # two by the change, one replaced by the login above
        "session.created": 5,  # two before, one by the change, two after
    }


async def test_a_wrong_current_password_changes_nothing(site: Site) -> None:
    other, this = [await site.sign_in() for _ in range(2)]

    answer = await this.post(URL, json=CHANGE | {"current_password": "wrong"})

    # Not 401: the session is fine, and the dashboard would send the person to sign in.
    assert (answer.status_code, answer.json()["error"]["code"]) == (403, "WRONG_PASSWORD")
    assert [(await c.get(ME)).status_code for c in (this, other)] == [200, 200]
    assert (await site.login(OLD))[1] == 200


async def test_the_new_password_follows_the_rules_of_registration(site: Site) -> None:
    this = await site.sign_in()
    for bad in ("Tr0ub4dor", "x" * 129):
        answer = await this.post(URL, json=CHANGE | {"new_password": bad})
        assert answer.status_code == 422
        assert bad not in answer.text


async def test_the_new_password_must_differ(site: Site) -> None:
    this = await site.sign_in()
    answer = await this.post(URL, json=CHANGE | {"new_password": OLD})
    assert answer.status_code == 422
    (detail,) = answer.json()["error"]["details"]
    assert detail["loc"] == ["body", "new_password"]
    assert "differs" in detail["msg"]
    assert OLD not in answer.text


async def test_attempts_are_limited_for_each_account(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    this, stranger = await site.sign_in(), await site.sign_in("someone-else@example.com")
    key = (await this.post("/api/v1/api-keys", json={"name": "k"})).json()["data"]["key"]
    script = await site.client(Authorization=f"Bearer {key}")
    monkeypatch.setitem(vars(rate_limits.PASSWORD_CHANGES), "windows", (Window(2, 86_400),))
    # A leaked key must neither change the password nor use the attempts up.
    for _ in range(3):
        refused = await script.post(URL, json=CHANGE)
        assert (refused.status_code, refused.json()["error"]["code"]) == (403, "SESSION_REQUIRED")

    wrong = CHANGE | {"current_password": "wrong"}
    statuses = [(await this.post(URL, json=body)).status_code for body in (wrong, wrong, CHANGE)]

    assert statuses == [403, 403, 429]
    assert (await stranger.post(URL, json=wrong)).status_code == 403


async def test_another_site_cannot_change_it(site: Site) -> None:
    this = await site.sign_in()
    answer = await this.post(URL, json=CHANGE, headers={"Origin": "https://evil.example"})
    assert (answer.status_code, answer.json()["error"]["code"]) == (403, "CSRF_CHECK_FAILED")
    assert (await site.login(OLD))[1] == 200


async def test_a_login_with_the_old_password_cannot_slip_in(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its password was checked before the change, its session would start after it."""
    this = await site.sign_in()
    checked, changed = asyncio.Event(), asyncio.Event()
    verify = passwords.verify_password

    async def slow_once(stored_hash: str, password: str) -> bool:
        monkeypatch.setattr(passwords, "verify_password", verify)
        result = await verify(stored_hash, password)
        checked.set()
        await changed.wait()
        return result

    monkeypatch.setattr(passwords, "verify_password", slow_once)
    late = asyncio.create_task(site.login(OLD))
    try:
        await asyncio.wait_for(checked.wait(), 10)
        assert (await this.post(URL, json=CHANGE)).status_code == 200
    finally:
        changed.set()
    client, status = await late
    assert status == 401
    assert (await client.get(ME)).status_code == 401


async def test_of_two_changes_at_once_one_wins(site: Site) -> None:
    first, second = [await site.sign_in() for _ in range(2)]
    candidates = [NEW, "a third long password"]
    answers = await asyncio.gather(
        *(
            client.post(URL, json=CHANGE | {"new_password": new})
            for client, new in zip((first, second), candidates, strict=True)
        )
    )
    statuses = [answer.status_code for answer in answers]
    assert statuses.count(200) == 1
    # The other finds its session ended, or, if it came late, never had one.
    assert set(statuses) <= {200, 401, 403}
    winner = candidates[statuses.index(200)]
    logins = [(await site.login(password))[1] for password in (OLD, *candidates)]
    assert logins == [200 if p == winner else 401 for p in (OLD, *candidates)]
