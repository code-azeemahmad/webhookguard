import logging

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from app.common.config import AppEnv, Settings
from app.common.errors import AppError
from app.main import create_app


@pytest.fixture
def app() -> FastAPI:
    app = create_app(Settings(app_env=AppEnv.TEST))

    @app.get("/_test/app-error")
    async def raise_app_error() -> None:
        raise AppError("ENDPOINT_NOT_FOUND", "The requested endpoint does not exist.", 404)

    @app.get("/_test/http-error")
    async def raise_http_error() -> None:
        raise HTTPException(status_code=403, detail="nope")

    @app.get("/_test/crash")
    async def crash() -> None:
        raise RuntimeError("database password=hunter2 leaked in message")

    @app.get("/_test/items/{item_id}")
    async def crash_with_path_param(item_id: str) -> None:
        raise RuntimeError("boom")

    @app.get("/_test/odd-status")
    async def odd_status() -> None:
        raise HTTPException(status_code=499, detail={"structured": True})

    @app.get("/_test/validated")
    async def validated(limit: int) -> dict[str, int]:
        return {"limit": limit}

    return app


async def test_app_error_uses_error_envelope(client: httpx.AsyncClient) -> None:
    response = await client.get("/_test/app-error")

    assert response.status_code == 404
    assert response.json() == {
        "success": False,
        "error": {
            "code": "ENDPOINT_NOT_FOUND",
            "message": "The requested endpoint does not exist.",
        },
    }


async def test_http_exception_maps_to_status_code_name(client: httpx.AsyncClient) -> None:
    response = await client.get("/_test/http-error")

    assert response.status_code == 403
    assert response.json() == {"success": False, "error": {"code": "FORBIDDEN", "message": "nope"}}


async def test_unknown_route_returns_not_found_envelope(client: httpx.AsyncClient) -> None:
    response = await client.get("/does-not-exist")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"


async def test_validation_error_does_not_echo_input(client: httpx.AsyncClient) -> None:
    response = await client.get("/_test/validated", params={"limit": "secret-token-abc"})

    body = response.json()
    assert response.status_code == 422
    assert body["success"] is False
    assert body["error"]["code"] == "VALIDATION_ERROR"
    assert body["error"]["details"][0]["loc"] == ["query", "limit"]
    assert "secret-token-abc" not in response.text


async def test_unhandled_exception_returns_generic_500_without_internals(
    client: httpx.AsyncClient,
) -> None:
    response = await client.get("/_test/crash")

    assert response.status_code == 500
    assert response.json() == {
        "success": False,
        "error": {"code": "INTERNAL_ERROR", "message": "An internal error occurred."},
    }
    assert "hunter2" not in response.text
    assert "Traceback" not in response.text


def test_app_error_rejects_non_error_status() -> None:
    with pytest.raises(ValueError):
        AppError("X", "y", 200)


async def test_unhandled_exception_is_not_reraised_to_server(app: FastAPI) -> None:
    # Default ASGITransport re-raises app exceptions; the envelope must be the
    # final word so uvicorn never logs a second, unredacted traceback.
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        response = await c.get("/_test/crash")

    assert response.status_code == 500


async def test_unhandled_exception_log_uses_route_template_not_concrete_path(
    client: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.ERROR):
        await client.get("/_test/items/capture-token-xyz")

    record = next(r for r in caplog.records if r.getMessage() == "unhandled_exception")
    assert record.__dict__["route"] == "/_test/items/{item_id}"
    assert "capture-token-xyz" not in caplog.text
    assert record.exc_info is not None


async def test_non_standard_status_with_structured_detail_is_handled(
    client: httpx.AsyncClient,
) -> None:
    response = await client.get("/_test/odd-status")

    assert response.status_code == 499
    assert response.json()["error"] == {"code": "HTTP_ERROR", "message": "Request failed."}


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (404, "NOT_FOUND"),
        (405, "METHOD_NOT_ALLOWED"),
        (413, "PAYLOAD_TOO_LARGE"),
        (422, "VALIDATION_ERROR"),
        (429, "RATE_LIMITED"),
    ],
)
def test_error_codes_are_stable_and_independent_of_python_version(status: int, code: str) -> None:
    from app.common.errors import error_code_for_status

    assert error_code_for_status(status) == code


async def test_method_not_allowed_envelope(client: httpx.AsyncClient) -> None:
    response = await client.post("/health")

    assert response.status_code == 405
    assert response.json()["error"]["code"] == "METHOD_NOT_ALLOWED"


async def test_no_free_database_connection_asks_the_sender_to_come_back(
    app: FastAPI, client: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    @app.get("/test/overloaded")
    async def overloaded() -> None:
        raise PoolTimeoutError("QueuePool limit of size 5 overflow 5 reached")

    with caplog.at_level(logging.WARNING):
        response = await client.get("/test/overloaded")

    assert response.status_code == 503
    assert response.headers["Retry-After"] == "5"
    assert response.json()["error"]["code"] == "SERVICE_BUSY"
    assert "QueuePool" not in response.text
    # One line, without a traceback: there is one for every request while it lasts.
    [record] = [r for r in caplog.records if r.name == "app.common.errors"]
    assert (record.message, record.exc_info) == ("database_connections_exhausted", None)
