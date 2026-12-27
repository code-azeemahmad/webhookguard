"""Cross-tenant isolation harness (ADR-017).

Every resource family registers a ``ResourceFamily``: how its owner creates a resource
(returning its IDs by path-parameter name), how the owner views it, and every operation that
addresses a single resource. For each family the harness checks that another tenant, using a
session and (where the family accepts keys) an API key:
- never sees the resource in listings;
- gets exactly the response it gets for IDs that do not exist (no existence oracle);
- changes nothing (the owner's view is identical before and after);
and, as a positive control, that the owner's own probes do not 404.

``test_every_operation_is_classified`` fails when any API operation is neither part of a
family nor exempt with a reason, so new routes must join the harness.
"""

import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text

from app.api.principal import CurrentTenant
from app.common.config import AppEnv, Settings
from app.db.engine import create_migration_engine
from app.main import create_app

pytestmark = pytest.mark.integration

ORIGIN = "http://localhost:8080"
PASSWORD = "correct horse battery staple"
PATH_PARAM = re.compile(r"\{([^}]+)\}")

Ids = Mapping[str, str]


@dataclass(frozen=True)
class Probe:
    method: str
    path: str  # OpenAPI template, e.g. /api/v1/api-keys/{key_id}
    body: Callable[[Ids], dict[str, Any]] | None = None  # may embed IDs (e.g. parent IDs)

    def url(self, ids: Ids) -> str:
        return PATH_PARAM.sub(lambda m: ids[m.group(1)], self.path)


@dataclass(frozen=True)
class ResourceFamily:
    name: str
    list_path: str
    create_path: str | None  # None: no such operation
    create: Callable[[httpx.AsyncClient], Awaitable[Ids]]
    # The owner's view of the resource; compared before/after foreign probes.
    view: Callable[[httpx.AsyncClient, Ids], Awaitable[Any]]
    probes: tuple[Probe, ...]
    id_key: str  # which Ids entry is the resource's own ID (for list membership)
    accepts_api_keys: bool  # False: session-only family (keys must get 403, never data)


async def _create_api_key(owner: httpx.AsyncClient) -> Ids:
    response = await owner.post("/api/v1/api-keys", json={"name": "isolation"})
    assert response.status_code == 201
    return {"key_id": str(response.json()["data"]["id"])}


async def _view_api_key(owner: httpx.AsyncClient, ids: Ids) -> Any:
    listed = (await owner.get("/api/v1/api-keys")).json()["data"]
    return next((item for item in listed if item["id"] == ids["key_id"]), None)


async def _create_endpoint(owner: httpx.AsyncClient) -> Ids:
    body = {"name": "isolation", "destination_url": "https://receiver.example.com/h"}
    response = await owner.post("/api/v1/endpoints", json=body)
    assert response.status_code == 201
    return {"endpoint_id": str(response.json()["data"]["id"])}


async def _view_endpoint(owner: httpx.AsyncClient, ids: Ids) -> Any:
    response = await owner.get(f"/api/v1/endpoints/{ids['endpoint_id']}")
    assert response.status_code == 200
    return response.json()["data"]


async def _create_event(owner: httpx.AsyncClient) -> Ids:
    body = {"name": "isolation", "destination_url": "https://receiver.example.com/h"}
    endpoint = (await owner.post("/api/v1/endpoints", json=body)).json()["data"]
    response = await owner.post(f"/webhooks/in/{endpoint['capture_token']}", content=b"{}")
    assert response.status_code == 202
    return {"event_id": str(response.json()["data"]["event_id"])}


async def _view_event(owner: httpx.AsyncClient, ids: Ids) -> Any:
    response = await owner.get(f"/api/v1/events/{ids['event_id']}")
    assert response.status_code == 200
    return response.json()["data"]


ENDPOINT = "/api/v1/endpoints/{endpoint_id}"
EVENT = "/api/v1/events/{event_id}"


VERIFICATION = {"provider": "github", "secret": "isolation-secret-1"}
OTHER_VERIFICATION = {"provider": "shopify", "secret": "isolation-secret-2"}


async def _create_signed_endpoint(owner: httpx.AsyncClient) -> Ids:
    ids = await _create_endpoint(owner)
    response = await owner.post(f"/api/v1/endpoints/{ids['endpoint_id']}/signing-secret")
    assert response.status_code == 201
    response = await owner.put(
        f"/api/v1/endpoints/{ids['endpoint_id']}/signature-verification", json=VERIFICATION
    )
    assert response.status_code == 200
    return ids


RESOURCE_FAMILIES = (
    ResourceFamily(
        name="api_keys",
        list_path="/api/v1/api-keys",
        create_path="/api/v1/api-keys",
        create=_create_api_key,
        view=_view_api_key,
        probes=(Probe("DELETE", "/api/v1/api-keys/{key_id}"),),
        id_key="key_id",
        accepts_api_keys=False,
    ),
    ResourceFamily(
        name="endpoints",
        list_path="/api/v1/endpoints",
        create_path="/api/v1/endpoints",
        create=_create_endpoint,
        view=_view_endpoint,
        probes=(
            Probe("GET", ENDPOINT),
            Probe("PATCH", ENDPOINT, body=lambda _: {"name": "taken over"}),
            Probe("POST", ENDPOINT + "/pause"),
            Probe("POST", ENDPOINT + "/resume"),
            Probe("DELETE", ENDPOINT),
        ),
        id_key="endpoint_id",
        accepts_api_keys=True,
    ),
    ResourceFamily(
        name="endpoint_secrets",  # sessions only (ADR-034); seen as part of the endpoint
        list_path="/api/v1/endpoints",
        create_path=None,
        create=_create_signed_endpoint,
        view=_view_endpoint,
        probes=(
            Probe("POST", ENDPOINT + "/rotate-token"),
            Probe("POST", ENDPOINT + "/signing-secret", lambda _: {"expire_old_now": True}),
            Probe("DELETE", ENDPOINT + "/signing-secret"),
            Probe("PUT", ENDPOINT + "/signature-verification", lambda _: OTHER_VERIFICATION),
            Probe("DELETE", ENDPOINT + "/signature-verification"),
        ),
        id_key="endpoint_id",
        accepts_api_keys=False,
    ),
    ResourceFamily(
        name="events",
        list_path="/api/v1/events",
        create_path=None,  # captured through /webhooks/in/{token}
        create=_create_event,
        view=_view_event,
        probes=(
            Probe("GET", EVENT),
            Probe("GET", EVENT + "/attempts"),
            Probe("POST", EVENT + "/replay"),
        ),
        id_key="event_id",
        accepts_api_keys=True,
    ),
)

# Operations that are not tenant resources, with the reason.
OPERATION_EXEMPT: dict[tuple[str, str], str] = {
    ("GET", "/health"): "liveness",
    ("GET", "/health/ready"): "readiness (internal only)",
    ("POST", "/api/v1/auth/register"): "creates the tenant",
    ("POST", "/api/v1/auth/login"): "credential exchange",
    ("POST", "/api/v1/auth/logout"): "acts on the presented session only",
    ("GET", "/api/v1/auth/me"): "returns the caller only",
    ("GET", "/api/v1/auth/sessions"): "the caller's sessions only (test_sessions_api.py)",
    ("POST", "/api/v1/auth/sessions/end-others"): "the caller's only (test_sessions_api.py)",
    ("POST", "/api/v1/auth/password"): "the caller's only (test_change_password.py)",
    ("GET", "/api/v1/usage"): "the caller's usage only (test_daily_limits.py)",
    ("GET", "/api/v1/analytics/overview"): "the caller's counts only (test_analytics.py)",
    ("GET", "/api/v1/analytics/report"): "the caller's counts only (test_analytics.py)",
    ("POST", "/webhooks/in/{token}"): "capture token identifies the endpoint (ADR-017 cat. 2)",
}


@pytest.fixture
async def app(clean_database: str, redis_url: str) -> AsyncIterator[FastAPI]:
    # Function-scoped on purpose: one test adds a route to it.
    app = create_app(
        Settings(
            app_env=AppEnv.TEST,
            database_url=clean_database,
            redis_url=redis_url,
            public_base_url=ORIGIN,
            encryption_keys="k1:" + "eHh4" * 10 + "eHg=",
        )
    )
    async with app.router.lifespan_context(app):
        yield app


def _client(app: FastAPI, **headers: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=ORIGIN, headers=headers
    )


@asynccontextmanager
async def _tenant(app: FastAPI, email: str) -> AsyncIterator[httpx.AsyncClient]:
    async with _client(app, Origin=ORIGIN) as client:
        creds = {"email": email, "password": PASSWORD}
        assert (await client.post("/api/v1/auth/register", json=creds)).status_code == 201
        assert (await client.post("/api/v1/auth/login", json=creds)).status_code == 200
        yield client


async def _api_key(session_client: httpx.AsyncClient) -> str:
    response = await session_client.post("/api/v1/api-keys", json={"name": "probe"})
    return str(response.json()["data"]["key"])


def _listed_ids(response: httpx.Response) -> set[str]:
    assert response.status_code == 200
    return {str(item["id"]) for item in response.json()["data"]}


def _audit_count(database_url: str) -> int:
    """All tenants' audit records: foreign probes must not add any (ADR-019)."""
    engine = create_migration_engine(database_url)
    try:
        with engine.connect() as conn:
            return int(conn.execute(text("SELECT count(*) FROM audit_logs")).scalar_one())
    finally:
        engine.dispose()


def _cookie(client: httpx.AsyncClient) -> str:
    return f"wg_session={client.cookies['wg_session']}"


def _deactivate(database_url: str, email: str) -> None:
    engine = create_migration_engine(database_url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text("UPDATE users SET is_active = false WHERE email = :email"), {"email": email}
            )
    finally:
        engine.dispose()


async def _send(client: httpx.AsyncClient, probe: Probe, ids: Ids) -> httpx.Response:
    body = probe.body(ids) if probe.body else None
    return await client.request(probe.method, probe.url(ids), json=body)


@pytest.mark.parametrize("family", RESOURCE_FAMILIES, ids=lambda f: f.name)
async def test_other_tenants_cannot_see_or_touch_resources(
    app: FastAPI, clean_database: str, family: ResourceFamily
) -> None:
    async with (
        _tenant(app, "owner@example.com") as owner,
        _tenant(app, "other@example.com") as other,
    ):
        other_key = await _api_key(other)
        ids = await family.create(owner)
        missing = {name: str(uuid.uuid4()) for name in ids}
        before = await family.view(owner, ids)
        assert before is not None
        audit_before = _audit_count(clean_database)

        assert ids[family.id_key] not in _listed_ids(await other.get(family.list_path))

        async with _client(app, Authorization=f"Bearer {other_key}") as other_by_key:
            for probe in family.probes:
                label = f"{probe.method} {probe.path}"
                foreign = await _send(other, probe, ids)
                absent = await _send(other, probe, missing)
                assert foreign.status_code == 404, label
                assert (foreign.status_code, foreign.json()) == (absent.status_code, absent.json())

                by_key = await _send(other_by_key, probe, ids)
                absent_by_key = await _send(other_by_key, probe, missing)
                expected = 404 if family.accepts_api_keys else 403
                assert by_key.status_code == expected, f"{label} via API key"
                assert (by_key.status_code, by_key.json()) == (
                    absent_by_key.status_code,
                    absent_by_key.json(),
                ), f"{label} via API key"

        assert await family.view(owner, ids) == before, "foreign probes changed the resource"
        assert _audit_count(clean_database) == audit_before, "foreign probes were audited"

        # Positive control: the probes reach a real handler for the owner.
        for probe in family.probes:
            response = await _send(owner, probe, ids)
            assert response.status_code != 404, f"owner {probe.method} {probe.path}"


async def _operations(app: FastAPI) -> set[tuple[str, str]]:
    async with _client(app) as client:
        schema = (await client.get("/openapi.json")).json()
    return {(method.upper(), path) for path, item in schema["paths"].items() for method in item}


async def test_every_operation_is_classified(app: FastAPI) -> None:
    operations = await _operations(app)
    in_families = {
        op
        for f in RESOURCE_FAMILIES
        for op in [
            ("GET", f.list_path),
            *([("POST", f.create_path)] if f.create_path else []),
            *((p.method, p.path) for p in f.probes),
        ]
    }
    classified = in_families | set(OPERATION_EXEMPT)

    assert operations - classified == set(), "register in RESOURCE_FAMILIES or OPERATION_EXEMPT"
    assert classified - operations == set(), "stale entries"


async def test_no_operation_accepts_bad_credentials(app: FastAPI, clean_database: str) -> None:
    """Each kind of dead credential, on every operation that is not public by design."""
    async with _tenant(app, "leaver@example.com") as leaver:
        inactive_cookie = _cookie(leaver)
        inactive_key = await _api_key(leaver)
    _deactivate(clean_database, "leaver@example.com")

    async with _tenant(app, "owner@example.com") as owner:
        revoked = (await owner.post("/api/v1/api-keys", json={"name": "revoked"})).json()["data"]
        assert (await owner.delete(f"/api/v1/api-keys/{revoked['id']}")).status_code == 200
        revoked_cookie = _cookie(owner)
        assert (await owner.post("/api/v1/auth/logout")).status_code == 200

    credentials = {
        "none": {},
        "forged session": {"Cookie": "wg_session=" + "A" * 43},
        "revoked session": {"Cookie": revoked_cookie},
        "session of an inactive account": {"Cookie": inactive_cookie},
        "forged key": {"Authorization": "Bearer wgk_" + "A" * 43},
        "revoked key": {"Authorization": f"Bearer {revoked['key']}"},
        "key of an inactive account": {"Authorization": f"Bearer {inactive_key}"},
    }
    protected = await _operations(app) - set(OPERATION_EXEMPT) | {("GET", "/api/v1/auth/me")}
    audit_before = _audit_count(clean_database)

    accepted = []
    for name, headers in credentials.items():
        async with _client(app, Origin=ORIGIN, **headers) as client:
            for method, path in sorted(protected):
                url = PATH_PARAM.sub(str(uuid.uuid4()), path)
                response = await client.request(method, url)
                if response.status_code != 401:
                    accepted.append((name, method, path, response.status_code))

    assert accepted == []
    assert _audit_count(clean_database) == audit_before


async def test_current_tenant_is_the_authenticated_user_for_both_credentials(
    app: FastAPI,
) -> None:
    @app.get("/api/v1/_tenant", include_in_schema=False)
    async def whoami(tenant: CurrentTenant) -> dict[str, str]:
        return {"tenant_id": str(tenant.tenant_id)}

    async with _tenant(app, "owner@example.com") as owner:
        me = (await owner.get("/api/v1/auth/me")).json()["data"]["id"]
        via_session = (await owner.get("/api/v1/_tenant")).json()["tenant_id"]
        key = await _api_key(owner)

    async with _client(app, Authorization=f"Bearer {key}") as script:
        via_key = (await script.get("/api/v1/_tenant")).json()["tenant_id"]

    assert via_session == via_key == me
