"""Correlation IDs and the access log (T061, ADR-039)."""

import re
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
from fastapi import FastAPI, Request, Response
from fastapi.responses import StreamingResponse
from starlette.requests import ClientDisconnect
from starlette.types import Message

from app.common.config import AppEnv, Settings
from app.common.logging import correlation_id_var
from app.main import create_app
from tests.log_lines import LogLines, captured_log_lines

NGINX_ID = "0123456789abcdef0123456789abcdef"


@pytest.fixture
def logs() -> Iterator[LogLines]:
    with captured_log_lines() as lines:
        yield lines


@pytest.fixture
def app() -> FastAPI:
    app = create_app(Settings(app_env=AppEnv.TEST))

    @app.get("/items/{item_id}")
    async def item(item_id: str) -> dict[str, str | None]:
        return {"correlation_id": correlation_id_var.get()}

    @app.get("/broken/{item_id}")
    async def broken(item_id: str) -> None:
        raise RuntimeError("boom")

    @app.get("/breaks-off")
    async def breaks_off() -> StreamingResponse:
        async def body() -> AsyncIterator[bytes]:
            yield b"a"
            raise RuntimeError("boom")

        return StreamingResponse(body())

    return app


def _client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://t"
    )


async def test_nginx_id_is_used_logged_and_returned(app: FastAPI, logs: LogLines) -> None:
    async with _client(app) as client:
        response = await client.get("/items/1", headers={"X-WG-Request-ID": NGINX_ID})

    assert response.json() == {"correlation_id": NGINX_ID}
    assert response.headers["x-request-id"] == NGINX_ID
    [line] = logs.named("http_request")
    assert line["correlation_id"] == NGINX_ID


@pytest.mark.parametrize("sent", [None, "", "x", NGINX_ID + "0", NGINX_ID.upper(), '"}\n{"a":"b'])
async def test_any_other_id_is_replaced(app: FastAPI, sent: str | None) -> None:
    headers = {} if sent is None else {"X-WG-Request-ID": sent}
    async with _client(app) as client:
        ids = [
            (await client.get("/items/1", headers=headers)).headers["x-request-id"]
            for _ in range(2)
        ]

    assert all(re.fullmatch("[0-9a-f]{32}", value) for value in ids)
    assert ids[0] != ids[1]


async def test_a_providers_own_request_id_is_not_ours(app: FastAPI) -> None:
    async with _client(app) as client:
        response = await client.get("/items/1", headers={"X-Request-ID": NGINX_ID})

    assert response.headers["x-request-id"] != NGINX_ID


async def test_log_has_the_route_but_no_path_query_or_address(app: FastAPI, logs: LogLines) -> None:
    async with _client(app) as client:
        await client.get("/items/path-zz9?token=query-zz9", headers={"User-Agent": "agent-zz9"})
        await client.get("/unknown-zz9")
        await client.request("ZZ9", "/items/1")

    lines = logs.named("http_request")
    assert [(line["method"], line["route"], line["status"]) for line in lines] == [
        ("GET", "/items/{item_id}", 200),
        ("GET", "unmatched", 404),
        ("OTHER", "/items/{item_id}", 405),
    ]
    assert all(isinstance(line["duration_ms"], int) for line in lines)
    assert "zz9" not in "".join(logs.lines).lower()
    assert "127.0.0.1" not in "".join(logs.lines)


async def test_unexpected_errors_share_the_id(app: FastAPI, logs: LogLines) -> None:
    async with _client(app) as client:
        response = await client.get("/broken/1")

    assert response.status_code == 500
    [error], [request] = logs.named("unhandled_exception"), logs.named("http_request")
    assert request["status"] == 500
    assert error["correlation_id"] == request["correlation_id"] == response.headers["x-request-id"]


async def test_an_answer_that_breaks_off_is_marked(app: FastAPI, logs: LogLines) -> None:
    async with _client(app) as client:
        await client.get("/breaks-off")

    [request] = logs.named("http_request")
    assert (request["status"], request["completed"]) == (200, False)


async def test_successful_health_checks_are_not_logged(app: FastAPI, logs: LogLines) -> None:
    async with _client(app) as client:
        assert (await client.get("/health")).status_code == 200
        assert (await client.get("/health/ready")).status_code == 503

    [request] = logs.named("http_request")
    assert (request["route"], request["status"]) == ("/health/ready", 503)


async def test_the_route_is_logged_in_full(app: FastAPI, logs: LogLines) -> None:
    async with _client(app) as client:
        await client.post("/api/v1/auth/login", json={})
        await client.post("/webhooks/in/zz9")

    assert [line["route"] for line in logs.named("http_request")] == [
        "/api/v1/auth/login",
        "/webhooks/in/{token}",
    ]
    assert "zz9" not in "".join(logs.lines)


async def test_a_client_that_leaves_during_its_upload_is_marked(
    app: FastAPI, logs: LogLines
) -> None:
    messages: list[Message] = [
        {"type": "http.request", "body": b"{", "more_body": True},
        {"type": "http.disconnect"},
    ]

    async def receive() -> Message:
        return messages.pop(0)

    async def send(_: Message) -> None:
        """Like uvicorn, which says nothing when the client is gone."""

    @app.post("/upload")
    async def upload(request: Request) -> Response:
        try:
            await request.body()
        except ClientDisconnect:
            return Response(status_code=400)
        raise AssertionError("the client left")

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/upload",
        "raw_path": b"/upload",
        "query_string": b"",
        "headers": [],
    }
    await app(scope, receive, send)

    [line] = logs.named("http_request")
    assert (line["status"], line["completed"]) == (400, False)
