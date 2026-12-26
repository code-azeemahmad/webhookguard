"""End-to-end auth behaviour through the HTTP API against real PostgreSQL (ADR-015)."""

import logging
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from app.common.config import AppEnv, Settings
from app.db.engine import create_migration_engine
from app.main import create_app
from app.modules.audit.models import ActorType
from app.modules.audit.trail import Actor

pytestmark = pytest.mark.integration

ORIGIN = "http://localhost:8080"
EMAIL = "Alice@Example.com"
PASSWORD = "correct horse battery staple"
COOKIE = "wg_session"


@pytest.fixture
def auth_settings(clean_database: str, redis_url: str) -> Settings:
    return Settings(
        app_env=AppEnv.TEST,
        database_url=clean_database,
        redis_url=redis_url,
        public_base_url=ORIGIN,
    )


@pytest.fixture
async def client(auth_settings: Settings) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(auth_settings)
    transport = httpx.ASGITransport(app=app)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=transport, base_url=ORIGIN, headers={"Origin": ORIGIN}
        ) as c:
            yield c


def _sql(database_url: str, statement: str, **params: Any) -> Any:
    engine = create_migration_engine(database_url)
    try:
        with engine.begin() as conn:
            result = conn.execute(text(statement), params)
            return result.all() if result.returns_rows else None
    finally:
        engine.dispose()


async def _register(client: httpx.AsyncClient, email: str = EMAIL) -> httpx.Response:
    return await client.post("/api/v1/auth/register", json={"email": email, "password": PASSWORD})


async def _login(client: httpx.AsyncClient, email: str = EMAIL) -> httpx.Response:
    return await client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})


# --- registration -------------------------------------------------------------------


async def test_register_creates_user_without_exposing_password(
    client: httpx.AsyncClient,
) -> None:
    response = await _register(client)

    assert response.status_code == 201
    data = response.json()["data"]
    assert data["email"] == "alice@example.com"
    assert set(data) == {"id", "email", "created_at"}
    assert PASSWORD not in response.text
    assert COOKIE not in response.cookies


async def test_register_duplicate_email_is_case_insensitive(client: httpx.AsyncClient) -> None:
    await _register(client)

    response = await _register(client, email="ALICE@example.COM")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "EMAIL_ALREADY_REGISTERED"


async def test_register_rejects_short_password_without_echoing_it(
    client: httpx.AsyncClient,
) -> None:
    response = await client.post(
        "/api/v1/auth/register", json={"email": EMAIL, "password": "tiny-secret"}
    )

    assert response.status_code == 422
    assert "tiny-secret" not in response.text


async def test_passwords_and_tokens_are_stored_only_as_hashes(
    client: httpx.AsyncClient, clean_database: str
) -> None:
    await _register(client)
    token = (await _login(client)).cookies[COOKIE]

    (password_hash,) = _sql(clean_database, "SELECT password_hash FROM users")[0]
    (token_hash,) = _sql(clean_database, "SELECT token_hash FROM user_sessions")[0]

    assert password_hash.startswith("$argon2id$")
    assert PASSWORD not in password_hash
    assert bytes(token_hash) != token.encode()
    assert len(bytes(token_hash)) == 32


# --- login / session cookie -----------------------------------------------------------


async def test_login_sets_hardened_session_cookie(client: httpx.AsyncClient) -> None:
    await _register(client)

    response = await _login(client)

    assert response.status_code == 200
    assert response.json()["data"]["email"] == "alice@example.com"
    set_cookie = response.headers["set-cookie"]
    assert set_cookie.startswith(f"{COOKIE}=")
    assert "HttpOnly" in set_cookie
    assert "SameSite=lax" in set_cookie
    assert "Path=/" in set_cookie
    assert "Max-Age=604800" in set_cookie
    assert "Secure" not in set_cookie  # test env; production uses __Host- + Secure
    assert response.headers["cache-control"] == "no-store"


async def test_me_returns_current_user_with_session(client: httpx.AsyncClient) -> None:
    await _register(client)
    await _login(client)

    response = await client.get("/api/v1/auth/me")

    assert response.status_code == 200
    assert response.json()["data"]["email"] == "alice@example.com"


@pytest.mark.parametrize("email", [EMAIL, "nobody@example.com"])
async def test_login_failures_are_indistinguishable(client: httpx.AsyncClient, email: str) -> None:
    await _register(client)

    response = await client.post(
        "/api/v1/auth/login", json={"email": email, "password": "wrong password!!"}
    )

    assert response.status_code == 401
    assert response.json() == {
        "success": False,
        "error": {"code": "INVALID_CREDENTIALS", "message": "Invalid email or password."},
    }
    assert COOKIE not in response.cookies


async def test_me_requires_session(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/v1/auth/me")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "NOT_AUTHENTICATED"


async def test_me_rejects_forged_session_token(client: httpx.AsyncClient) -> None:
    client.cookies.set(COOKIE, "forged-token-value")

    assert (await client.get("/api/v1/auth/me")).status_code == 401


# --- logout / rotation / expiry -------------------------------------------------------


async def test_logout_revokes_session_server_side(client: httpx.AsyncClient) -> None:
    await _register(client)
    token = (await _login(client)).cookies[COOKIE]

    response = await client.post("/api/v1/auth/logout")

    assert response.status_code == 200
    assert 'wg_session=""' in response.headers["set-cookie"]
    # Replaying the old cookie must fail: revocation is server-side, not just cookie deletion.
    client.cookies.set(COOKIE, token)
    assert (await client.get("/api/v1/auth/me")).status_code == 401


async def test_logout_without_session_is_idempotent(client: httpx.AsyncClient) -> None:
    assert (await client.post("/api/v1/auth/logout")).status_code == 200


async def test_login_rotates_and_revokes_presented_session(client: httpx.AsyncClient) -> None:
    await _register(client)
    first = (await _login(client)).cookies[COOKIE]

    second = (await _login(client)).cookies[COOKIE]

    assert first != second
    client.cookies.set(COOKIE, first)
    assert (await client.get("/api/v1/auth/me")).status_code == 401
    client.cookies.set(COOKIE, second)
    assert (await client.get("/api/v1/auth/me")).status_code == 200


async def test_idle_session_expires(client: httpx.AsyncClient, clean_database: str) -> None:
    await _register(client)
    await _login(client)
    _sql(clean_database, "UPDATE user_sessions SET last_seen_at = now() - interval '31 minutes'")

    assert (await client.get("/api/v1/auth/me")).status_code == 401


async def test_absolute_session_lifetime_is_enforced(
    client: httpx.AsyncClient, clean_database: str
) -> None:
    await _register(client)
    await _login(client)
    _sql(
        clean_database,
        "UPDATE user_sessions SET created_at = now() - interval '8 days', "
        "expires_at = now() - interval '1 second'",
    )

    assert (await client.get("/api/v1/auth/me")).status_code == 401


async def test_activity_extends_idle_window(client: httpx.AsyncClient, clean_database: str) -> None:
    await _register(client)
    await _login(client)
    _sql(clean_database, "UPDATE user_sessions SET last_seen_at = now() - interval '5 minutes'")

    assert (await client.get("/api/v1/auth/me")).status_code == 200

    ((fresh,),) = _sql(
        clean_database,
        "SELECT last_seen_at > now() - interval '1 minute' FROM user_sessions",
    )
    assert fresh is True


async def test_deactivated_user_cannot_log_in_or_use_session(
    client: httpx.AsyncClient, clean_database: str
) -> None:
    await _register(client)
    await _login(client)
    _sql(clean_database, "UPDATE users SET is_active = false")

    assert (await client.get("/api/v1/auth/me")).status_code == 401
    assert (await _login(client)).status_code == 401


# --- CSRF -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "https://evil.example"},
        {"Origin": "null"},
        {"Origin": "", "Sec-Fetch-Site": "cross-site"},
    ],
)
async def test_cross_site_login_is_rejected(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    await _register(client)

    response = await client.post(
        "/api/v1/auth/login", json={"email": EMAIL, "password": PASSWORD}, headers=headers
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "CSRF_CHECK_FAILED"


async def test_requests_without_origin_or_fetch_metadata_are_rejected(
    auth_settings: Settings,
) -> None:
    app = create_app(auth_settings)
    transport = httpx.ASGITransport(app=app)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as bare:
            response = await bare.post(
                "/api/v1/auth/register", json={"email": EMAIL, "password": PASSWORD}
            )

    assert response.status_code == 403


async def test_same_origin_fetch_metadata_is_accepted_without_origin(
    auth_settings: Settings,
) -> None:
    app = create_app(auth_settings)
    transport = httpx.ASGITransport(app=app)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=transport, base_url=ORIGIN, headers={"Sec-Fetch-Site": "same-origin"}
        ) as c:
            response = await c.post(
                "/api/v1/auth/register", json={"email": EMAIL, "password": PASSWORD}
            )

    assert response.status_code == 201


async def test_cross_site_logout_does_not_revoke_session(client: httpx.AsyncClient) -> None:
    await _register(client)
    await _login(client)

    response = await client.post("/api/v1/auth/logout", headers={"Origin": "https://evil.example"})

    assert response.status_code == 403
    assert (await client.get("/api/v1/auth/me")).status_code == 200


async def test_safe_methods_are_not_origin_checked(client: httpx.AsyncClient) -> None:
    await _register(client)
    await _login(client)

    response = await client.get("/api/v1/auth/me", headers={"Origin": "https://evil.example"})

    assert response.status_code == 200


async def test_failed_login_keeps_presented_session(client: httpx.AsyncClient) -> None:
    await _register(client)
    await _login(client)

    response = await client.post(
        "/api/v1/auth/login", json={"email": EMAIL, "password": "wrong password!!"}
    )

    assert response.status_code == 401
    assert (await client.get("/api/v1/auth/me")).status_code == 200


async def test_recent_activity_does_not_rewrite_last_seen(
    client: httpx.AsyncClient, clean_database: str
) -> None:
    await _register(client)
    await _login(client)
    _sql(clean_database, "UPDATE user_sessions SET last_seen_at = now() - interval '10 seconds'")

    assert (await client.get("/api/v1/auth/me")).status_code == 200

    ((unchanged,),) = _sql(
        clean_database,
        "SELECT last_seen_at < now() - interval '9 seconds' FROM user_sessions",
    )
    assert unchanged is True


async def test_login_with_outdated_hash_upgrades_and_returns_user(
    client: httpx.AsyncClient, clean_database: str
) -> None:
    from argon2 import PasswordHasher

    weak = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash(PASSWORD)
    _sql(
        clean_database,
        "INSERT INTO users (id, email, password_hash) VALUES (gen_random_uuid(), :e, :h)",
        e="legacy@example.com",
        h=weak,
    )

    response = await _login(client, email="legacy@example.com")

    assert response.status_code == 200
    assert response.json()["data"]["email"] == "legacy@example.com"
    ((stored,),) = _sql(clean_database, "SELECT password_hash FROM users")
    assert stored != weak


# --- deployed cookie (__Host- prefix, Secure) --------------------------------------------

DEPLOYED_ORIGIN = "https://wg.example.com"
SECURE_COOKIE = "__Host-wg_session"


async def test_deployed_cookie_uses_host_prefix_and_secure_on_set_and_delete(
    clean_database: str, redis_acl_urls: dict[str, str]
) -> None:
    settings = Settings(
        app_env=AppEnv.STAGING,
        database_url=clean_database,
        redis_url=redis_acl_urls["wg_api"],  # deployed envs require a named ACL user
        secret_key="s" * 48,
        encryption_keys="k1:" + "eHh4" * 10 + "eHg=",
        public_base_url=DEPLOYED_ORIGIN,
    )
    app = create_app(settings)
    transport = httpx.ASGITransport(app=app)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=transport, base_url=DEPLOYED_ORIGIN, headers={"Origin": DEPLOYED_ORIGIN}
        ) as c:
            await _register(c)
            login = await _login(c)
            me = await c.get("/api/v1/auth/me")
            logout = await c.post("/api/v1/auth/logout")

    set_cookie = login.headers["set-cookie"]
    assert set_cookie.startswith(f"{SECURE_COOKIE}=")
    for attribute in ("Secure", "HttpOnly", "Path=/", "SameSite=lax"):
        assert attribute in set_cookie
    assert "Domain" not in set_cookie  # __Host- forbids Domain
    assert me.status_code == 200

    cleared = logout.headers["set-cookie"]
    assert cleared.startswith(f'{SECURE_COOKIE}=""')
    for attribute in ("Secure", "Path=/", "Max-Age=0"):
        assert attribute in cleared


# --- audit (ADR-040) ------------------------------------------------------------------

AUDIT = (
    "SELECT a.action, a.resource_type, a.actor_type, a.details, u.email, s.revoked_at IS NULL"
    " FROM audit_logs a JOIN users u ON u.id = a.user_id"
    " LEFT JOIN user_sessions s ON s.id = a.resource_id AND s.user_id = a.user_id"
    " ORDER BY a.created_at, a.action DESC"
)


async def test_login_and_logout_are_audited_once(
    client: httpx.AsyncClient, clean_database: str
) -> None:
    await _register(client)
    token = (await _login(client)).cookies[COOKIE]
    for _ in range(2):  # the second one ends nothing
        client.cookies.set(COOKIE, token)
        assert (await client.post("/api/v1/auth/logout")).status_code == 200

    assert _sql(clean_database, AUDIT) == [
        ("session.created", "session", "session", {}, "alice@example.com", False),
        ("session.revoked", "session", "session", {}, "alice@example.com", False),
    ]


async def test_a_replaced_session_is_audited_for_its_own_owner(
    client: httpx.AsyncClient, clean_database: str
) -> None:
    await _register(client)
    await _register(client, "bob@example.com")
    await _login(client)

    await _login(client, "bob@example.com")

    rows = [(row[0], row[4], row[5]) for row in _sql(clean_database, AUDIT)]
    assert sorted(rows) == [
        ("session.created", "alice@example.com", False),
        ("session.created", "bob@example.com", True),
        ("session.revoked", "alice@example.com", False),
    ]


async def test_a_session_never_changes_without_its_audit_record(
    client: httpx.AsyncClient, clean_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _register(client)
    await _login(client)
    before = _sql(clean_database, "SELECT id, revoked_at FROM user_sessions")
    # An API key as the actor, but without the key: the database refuses the audit record.
    monkeypatch.setattr(Actor, "session", lambda: Actor(ActorType.API_KEY))

    assert (await _login(client)).status_code == 500
    assert (await client.post("/api/v1/auth/logout")).status_code == 500

    assert _sql(clean_database, "SELECT id, revoked_at FROM user_sessions") == before
    assert before[0][1] is None


async def test_failed_logins_are_logged_without_what_was_typed(
    client: httpx.AsyncClient, clean_database: str, caplog: pytest.LogCaptureFixture
) -> None:
    user_id = (await _register(client)).json()["data"]["id"]
    caplog.set_level(logging.INFO, logger="app")
    wrong = {"email": EMAIL, "password": "wrong-password-zz9"}

    await client.post("/api/v1/auth/login", json=wrong)
    await _login(client, "typed-zz9@example.com")
    _sql(clean_database, "UPDATE users SET is_active = false")
    await _login(client)

    failures = [vars(r) for r in caplog.records if r.message == "login_failed"]
    assert [(f["reason"], f["user_id"]) for f in failures] == [
        ("wrong_password", user_id),
        ("unknown_email", None),
        ("inactive", user_id),
    ]
    logged = " ".join(str(vars(record)) for record in caplog.records)
    assert "zz9" not in logged and "example.com" not in logged
    assert _sql(clean_database, "SELECT count(*) FROM audit_logs") == [(0,)]
