"""Signing secrets through the API, and signed deliveries over real TLS (T042, ADR-034)."""

import asyncio
import base64
import hashlib
import hmac
import logging
import ssl
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.common.config import AppEnv, Settings
from app.common.encryption import SecretCipher
from app.db.engine import create_sync_db_engine
from app.main import create_app
from app.modules.delivery.claims import DeliveryClaim, DeliveryClaimer
from app.modules.delivery.forwarding import OutboundWebhook
from app.modules.delivery.transport import OutboundTransport
from app.modules.signing import reencrypt
from app.modules.signing.reencrypt import ReencryptionResult, SecretReencryptor
from app.workers.delivery import DeliveryProcessor
from tests.tls_receiver import RECEIVER_HOST, TlsReceiver, make_certificate, running_receiver

pytestmark = pytest.mark.integration

ORIGIN = "http://localhost:8080"
CREDENTIALS = {"email": "a@example.com", "password": "correct horse battery staple"}
KEY_1 = "k1:" + base64.b64encode(b"1" * 32).decode()
KEY_2 = "k2:" + base64.b64encode(b"2" * 32).decode()
BODY = b'{"raw":\x00\xff}'
SIGNING_OFF = {"enabled": False, "secret_created_at": None, "old_secret_expires_at": None}


def _cipher(keys: str = KEY_1) -> SecretCipher:
    return SecretCipher.from_keys(SecretStr(keys))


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


@pytest.fixture
async def endpoint(owner: httpx.AsyncClient) -> dict[str, Any]:
    body = {"name": "E", "destination_url": f"https://{RECEIVER_HOST}/h"}
    response = await owner.post("/api/v1/endpoints", json=body)
    assert response.status_code == 201
    data: dict[str, Any] = response.json()["data"]
    return data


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


async def _issue(
    owner: httpx.AsyncClient, endpoint: dict[str, Any], **body: Any
) -> tuple[str, dict[str, Any]]:
    response = await owner.post(f"{_url(endpoint)}/signing-secret", json=body or None)
    assert response.status_code == 201, response.text
    assert response.headers["cache-control"] == "no-store"
    data = response.json()["data"]
    return data["signing_secret"], data["signing"]


# --- API ------------------------------------------------------------------------------------


async def test_secret_is_shown_once_and_stored_encrypted(
    owner: httpx.AsyncClient,
    endpoint: dict[str, Any],
    engine: Engine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    assert endpoint["signing"] == SIGNING_OFF

    with caplog.at_level(logging.DEBUG):
        secret, signing = await _issue(owner, endpoint)

    raw = base64.b64decode(secret.removeprefix("whsec_"))
    assert secret.startswith("whsec_") and len(raw) == 32
    assert signing["enabled"] is True and signing["old_secret_expires_at"] is None
    one = await owner.get(_url(endpoint))
    listed = await owner.get("/api/v1/endpoints")
    paused = await owner.post(f"{_url(endpoint)}/pause")
    assert one.json()["data"]["signing"] == signing
    assert listed.json()["data"][0]["signing"] == signing
    assert paused.json()["data"]["signing"] == signing
    assert secret not in one.text + listed.text + paused.text

    [(key_id, ciphertext)] = _rows(
        engine, "SELECT key_id, ciphertext FROM endpoint_signing_secrets"
    )
    assert key_id == "k1" and raw not in ciphertext and secret.encode() not in ciphertext
    [(details,)] = _rows(
        engine, "SELECT details::text FROM audit_logs WHERE action LIKE '%signing%'"
    )
    assert details == "{}"
    assert secret not in " ".join(repr(vars(r)) for r in caplog.records)


async def test_rotation_overlaps_and_a_second_one_is_refused(
    owner: httpx.AsyncClient, endpoint: dict[str, Any], engine: Engine
) -> None:
    first, _ = await _issue(owner, endpoint)
    second, signing = await _issue(owner, endpoint)

    assert first != second
    created, old_end = (
        datetime.fromisoformat(signing[k]) for k in ("secret_created_at", "old_secret_expires_at")
    )
    assert old_end - created == timedelta(hours=24)

    before = _rows(engine, "SELECT id FROM endpoint_signing_secrets ORDER BY id")
    refused = await owner.post(f"{_url(endpoint)}/signing-secret")
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "ROTATION_IN_PROGRESS"
    assert _rows(engine, "SELECT id FROM endpoint_signing_secrets ORDER BY id") == before

    # Once the old secret has run out, the next rotation deletes it.
    _execute(
        engine,
        "UPDATE endpoint_signing_secrets SET created_at = now() - interval '2 days',"
        " expires_at = now() - interval '1 second' WHERE expires_at IS NOT NULL",
    )
    assert (await owner.get(_url(endpoint))).json()["data"]["signing"][
        "old_secret_expires_at"
    ] is None
    await _issue(owner, endpoint)
    assert len(_rows(engine, "SELECT id FROM endpoint_signing_secrets")) == 2


async def test_leaked_secret_ends_at_once(
    owner: httpx.AsyncClient, endpoint: dict[str, Any], engine: Engine
) -> None:
    await _issue(owner, endpoint)
    await _issue(owner, endpoint)

    _, signing = await _issue(owner, endpoint, expire_old_now=True)

    assert signing["old_secret_expires_at"] is None
    assert _rows(engine, "SELECT expires_at FROM endpoint_signing_secrets") == [(None,)]
    assert _rows(
        engine,
        "SELECT action, actor_type, details::text FROM audit_logs"
        " WHERE action LIKE '%signing%' ORDER BY created_at",
    ) == [
        ("endpoint.signing_secret_created", "session", "{}"),
        ("endpoint.signing_secret_rotated", "session", '{"expire_old_now": false}'),
        ("endpoint.signing_secret_rotated", "session", '{"expire_old_now": true}'),
    ]


async def test_simultaneous_requests_never_end_a_secret_already_handed_out(
    owner: httpx.AsyncClient, endpoint: dict[str, Any], engine: Engine
) -> None:
    await _issue(owner, endpoint)

    responses = await asyncio.gather(
        *(owner.post(f"{_url(endpoint)}/signing-secret") for _ in range(3))
    )

    assert sorted(r.status_code for r in responses) == [201, 409, 409]
    assert len(_rows(engine, "SELECT id FROM endpoint_signing_secrets")) == 2


async def test_removing_the_secret_or_the_endpoint_deletes_it(
    owner: httpx.AsyncClient, endpoint: dict[str, Any], engine: Engine
) -> None:
    await _issue(owner, endpoint)
    await _issue(owner, endpoint)

    for _ in range(2):  # idempotent
        assert (await owner.delete(f"{_url(endpoint)}/signing-secret")).status_code == 200

    assert _rows(engine, "SELECT id FROM endpoint_signing_secrets") == []
    assert (await owner.get(_url(endpoint))).json()["data"]["signing"] == SIGNING_OFF
    removed = "SELECT count(*) FROM audit_logs WHERE action = 'endpoint.signing_secret_removed'"
    assert _rows(engine, removed) == [(1,)]

    await _issue(owner, endpoint)
    assert (await owner.delete(_url(endpoint))).status_code == 200
    assert _rows(engine, "SELECT id FROM endpoint_signing_secrets") == []
    assert (await owner.post(f"{_url(endpoint)}/signing-secret")).status_code == 404


async def test_api_key_cannot_change_secrets(
    app: FastAPI, owner: httpx.AsyncClient, endpoint: dict[str, Any], engine: Engine
) -> None:
    await _issue(owner, endpoint)
    key = (await owner.post("/api/v1/api-keys", json={"name": "k"})).json()["data"]["key"]
    before = _rows(engine, "SELECT id, expires_at FROM endpoint_signing_secrets")

    async with _client(app, Authorization=f"Bearer {key}") as script:
        for method in ("POST", "DELETE"):
            response = await script.request(method, f"{_url(endpoint)}/signing-secret")
            assert response.status_code == 403
            assert response.json()["error"]["code"] == "SESSION_REQUIRED"
        assert (await script.get(_url(endpoint))).json()["data"]["signing"]["enabled"] is True

    assert _rows(engine, "SELECT id, expires_at FROM endpoint_signing_secrets") == before


@pytest.mark.parametrize("body", [{"expire_old_now": "yes"}, {"expire_old": True}, []])
async def test_invalid_body_changes_nothing(
    owner: httpx.AsyncClient, endpoint: dict[str, Any], engine: Engine, body: Any
) -> None:
    response = await owner.post(f"{_url(endpoint)}/signing-secret", json=body)

    assert response.status_code == 422
    assert _rows(engine, "SELECT id FROM endpoint_signing_secrets") == []


async def test_server_without_keys_refuses_new_secrets(
    clean_database: str, redis_url: str, owner: httpx.AsyncClient, endpoint: dict[str, Any]
) -> None:
    app = create_app(_settings(clean_database, redis_url, keys=None))
    async with app.router.lifespan_context(app), _client(app, Origin=ORIGIN) as client:
        assert (await client.post("/api/v1/auth/login", json=CREDENTIALS)).status_code == 200
        response = await client.post(f"{_url(endpoint)}/signing-secret")
        read = await client.get(_url(endpoint))

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "SIGNING_UNAVAILABLE"
    assert read.json()["data"]["signing"] == SIGNING_OFF


# --- Delivery -------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def certificate(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    return make_certificate(tmp_path_factory.mktemp("tls"))


@pytest.fixture
def receiver(certificate: tuple[Path, Path]) -> Iterator[TlsReceiver]:
    with running_receiver(*certificate) as running:
        yield running


class Worker:
    def __init__(self, engine: Engine, receiver: TlsReceiver, certificate: Path) -> None:
        self._sessions = sessionmaker(engine, expire_on_commit=False)
        context = ssl.create_default_context(cafile=str(certificate))
        self._transport = OutboundTransport(receiver.proxy_url, ssl_context=context)

    async def deliver(self, event_id: str, cipher: SecretCipher | None) -> None:
        processor = DeliveryProcessor(self._sessions, self._transport, 5, 5, cipher)
        await asyncio.to_thread(processor, uuid.UUID(event_id))


@pytest.fixture
def worker(engine: Engine, receiver: TlsReceiver, certificate: tuple[Path, Path]) -> Worker:
    receiver.respond = lambda conn: conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")
    return Worker(engine, receiver, certificate[0])


async def _capture(owner: httpx.AsyncClient, endpoint: dict[str, Any]) -> str:
    headers = {
        "webhook-signature": "v1,providers-own",
        "X-WebhookGuard-Signature": "v1,forged",
        "X-WebhookGuard-Timestamp": "1",
    }
    response = await owner.post(
        f"/webhooks/in/{endpoint['capture_token']}", content=BODY, headers=headers
    )
    assert response.status_code == 202
    return str(response.json()["data"]["event_id"])


def _received(receiver: TlsReceiver) -> tuple[dict[str, str], bytes]:
    head, body = receiver.requests[-1]
    pairs = [line.split(": ", 1) for line in head.decode().split("\r\n")[1:] if line]
    names = [name.lower() for name, _ in pairs]
    assert len(names) == len(set(names))
    return {name.lower(): value for name, value in pairs}, body


def _verifies(secret: str, headers: dict[str, str], body: bytes) -> bool:
    """What a receiver does, written from the documentation."""
    key = base64.b64decode(secret.removeprefix("whsec_"))
    event_id, timestamp = headers["x-webhookguard-event-id"], headers["x-webhookguard-timestamp"]
    content = f"{event_id}.{timestamp}.".encode() + body
    expected = base64.b64encode(hmac.new(key, content, hashlib.sha256).digest()).decode()
    return f"v1,{expected}" in headers["x-webhookguard-signature"].split(" ")


async def test_delivery_is_signed_with_every_valid_secret(
    owner: httpx.AsyncClient,
    endpoint: dict[str, Any],
    engine: Engine,
    receiver: TlsReceiver,
    worker: Worker,
) -> None:
    await worker.deliver(await _capture(owner, endpoint), _cipher())
    headers, _ = _received(receiver)
    assert headers["webhook-signature"] == "v1,providers-own"  # forwarded untouched
    assert "x-webhookguard-signature" not in headers  # not signing yet; forged ones dropped
    assert "x-webhookguard-timestamp" not in headers

    first, _ = await _issue(owner, endpoint)
    await worker.deliver(await _capture(owner, endpoint), _cipher())
    headers, body = _received(receiver)
    assert body == BODY and _verifies(first, headers, body)
    assert abs(int(headers["x-webhookguard-timestamp"]) - time.time()) < 30
    assert headers["webhook-signature"] == "v1,providers-own"

    second, _ = await _issue(owner, endpoint)
    await worker.deliver(await _capture(owner, endpoint), _cipher())
    headers, body = _received(receiver)
    assert _verifies(first, headers, body) and _verifies(second, headers, body)

    _execute(
        engine,
        "UPDATE endpoint_signing_secrets SET created_at = now() - interval '2 days',"
        " expires_at = now() - interval '1 second' WHERE expires_at IS NOT NULL",
    )
    await worker.deliver(await _capture(owner, endpoint), _cipher())
    headers, body = _received(receiver)
    assert _verifies(second, headers, body) and not _verifies(first, headers, body)


async def test_event_waits_without_using_an_attempt_until_its_secret_can_be_read(
    owner: httpx.AsyncClient,
    endpoint: dict[str, Any],
    engine: Engine,
    receiver: TlsReceiver,
    worker: Worker,
) -> None:
    secret, _ = await _issue(owner, endpoint)
    event_id = await _capture(owner, endpoint)

    for cipher in (None, _cipher(KEY_2)):
        await worker.deliver(event_id, cipher)
        assert receiver.requests == []
        assert _rows(engine, "SELECT status, attempt_count, last_error FROM webhook_events") == [
            ("retry_scheduled", 0, "signing_unavailable")
        ]
        _execute(engine, "UPDATE webhook_events SET next_attempt_at = now()")

    await worker.deliver(event_id, _cipher(f"{KEY_2},{KEY_1}"))
    assert _verifies(secret, *_received(receiver))
    assert _rows(engine, "SELECT status, attempt_count FROM webhook_events") == [("delivered", 1)]


# --- Changing the encryption key --------------------------------------------------------------


async def test_reencryption_moves_every_secret_to_the_first_key(
    owner: httpx.AsyncClient,
    endpoint: dict[str, Any],
    engine: Engine,
    receiver: TlsReceiver,
    worker: Worker,
) -> None:
    first, _ = await _issue(owner, endpoint)
    second, _ = await _issue(owner, endpoint)
    sessions: sessionmaker[Session] = sessionmaker(engine)

    # Without the old key nothing changes, and it ends.
    assert SecretReencryptor(sessions, _cipher(KEY_2)).run() == ReencryptionResult(failed=2)
    both = SecretReencryptor(sessions, _cipher(f"{KEY_2},{KEY_1}"))
    assert both.run() == ReencryptionResult(changed=2)
    assert both.run() == ReencryptionResult(unchanged=2)

    # An ID used again for another key: the old key must not be removed.
    reused = SecretReencryptor(sessions, _cipher("k2:" + KEY_1.removeprefix("k1:")))
    assert reused.run() == ReencryptionResult(failed=2)

    await worker.deliver(await _capture(owner, endpoint), _cipher(KEY_2))
    received = _received(receiver)
    assert _verifies(first, *received) and _verifies(second, *received)


async def test_reencryption_holds_one_secret_at_a_time(
    owner: httpx.AsyncClient, endpoint: dict[str, Any], engine: Engine
) -> None:
    """Holding several could deadlock with a rotation, which locks them in its own order."""
    await _issue(owner, endpoint)
    await _issue(owner, endpoint)
    [(first,), (last,)] = _rows(engine, "SELECT id FROM endpoint_signing_secrets ORDER BY id")
    reencryptor = SecretReencryptor(sessionmaker(engine), _cipher(f"{KEY_2},{KEY_1}"))
    lock = "SELECT 1 FROM endpoint_signing_secrets WHERE id = :id FOR UPDATE"
    waiting = text(
        "SELECT count(*) FROM pg_locks WHERE NOT granted"
        " AND pg_backend_pid() = ANY(pg_blocking_pids(pid))"
    )

    with engine.begin() as rotation:
        rotation.execute(text(lock), {"id": last})
        running = asyncio.create_task(asyncio.to_thread(reencryptor.run))
        for _ in range(100):  # until the command waits for the last one
            if rotation.execute(waiting).scalar_one():
                break
            await asyncio.sleep(0.1)
        else:
            pytest.fail("the command never waited for the locked secret")
        rotation.execute(text(lock + " NOWAIT"), {"id": first})

    assert await running == ReencryptionResult(changed=2)


@pytest.mark.parametrize(("keys", "exit_code"), [(f"{KEY_2},{KEY_1}", None), (KEY_2, 1), (None, 1)])
async def test_reencryption_command_reports_failure(
    owner: httpx.AsyncClient,
    endpoint: dict[str, Any],
    clean_database: str,
    redis_url: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    keys: str | None,
    exit_code: int | None,
) -> None:
    await _issue(owner, endpoint)
    settings = _settings(clean_database, redis_url, keys)
    monkeypatch.setattr(reencrypt, "get_settings", lambda: settings)
    monkeypatch.setattr(reencrypt, "configure_logging", lambda *_, **__: None)

    if exit_code is None:
        with caplog.at_level(logging.INFO):
            reencrypt.main()
        logged = vars(caplog.records[-1])
        # The operator checks these before removing the old key.
        assert (logged["encryption_key_id"], logged["changed"], logged["failed"]) == ("k2", 1, 0)
        return
    with pytest.raises(SystemExit) as exc:
        reencrypt.main()
    assert exc.value.code == exit_code


async def test_secret_copied_to_another_endpoint_is_not_used(
    owner: httpx.AsyncClient,
    endpoint: dict[str, Any],
    engine: Engine,
    receiver: TlsReceiver,
    worker: Worker,
) -> None:
    await _issue(owner, endpoint)
    body = {"name": "F", "destination_url": f"https://{RECEIVER_HOST}/f"}
    other = (await owner.post("/api/v1/endpoints", json=body)).json()["data"]
    _execute(
        engine,
        f"UPDATE endpoint_signing_secrets SET endpoint_id = '{other['id']}'",  # noqa: S608
    )

    await worker.deliver(await _capture(owner, other), _cipher())

    assert receiver.requests == []
    assert _rows(engine, "SELECT status, attempt_count, last_error FROM webhook_events") == [
        ("retry_scheduled", 0, "signing_unavailable")
    ]


async def test_delete_during_a_claim_does_not_unsign_the_delivery(
    owner: httpx.AsyncClient,
    endpoint: dict[str, Any],
    engine: Engine,
    receiver: TlsReceiver,
    worker: Worker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret, _ = await _issue(owner, endpoint)
    event_id = await _capture(owner, endpoint)
    load_request = DeliveryClaimer.load_request

    def delete_first(claimer: DeliveryClaimer, claim: DeliveryClaim) -> OutboundWebhook:
        _execute(engine, "UPDATE webhook_endpoints SET deleted_at = now()")
        _execute(engine, "DELETE FROM endpoint_signing_secrets")
        return load_request(claimer, claim)

    monkeypatch.setattr(DeliveryClaimer, "load_request", delete_first)
    await worker.deliver(event_id, _cipher())

    assert _verifies(secret, *_received(receiver))
