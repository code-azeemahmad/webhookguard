import httpx
import pytest

from app.common.config import AppEnv, Settings
from app.main import create_app


async def test_readiness_reports_not_configured_dependencies(
    client: httpx.AsyncClient,
) -> None:
    response = await client.get("/health/ready")

    assert response.status_code == 503
    body = response.json()
    assert body["success"] is False
    assert body["error"]["code"] == "NOT_READY"
    assert body["error"]["details"] == [
        {"check": "database", "status": "not_configured"},
        {"check": "redis", "status": "not_configured"},
    ]


async def test_readiness_reports_unavailable_when_dependencies_unreachable(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Port 1 on loopback refuses connections immediately; no container needed.
    settings = Settings(
        app_env=AppEnv.TEST,
        database_url="postgresql://u:pw-xyz@127.0.0.1:1/d",
        redis_url="redis://:pw-xyz@127.0.0.1:1/0",
    )
    app = create_app(settings)
    transport = httpx.ASGITransport(app=app)

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            response = await client.get("/health/ready")

    assert response.status_code == 503
    assert response.json()["error"]["details"] == [
        {"check": "database", "status": "unavailable"},
        {"check": "redis", "status": "unavailable"},
    ]
    assert "pw-xyz" not in response.text
    assert "pw-xyz" not in caplog.text


async def test_readiness_without_lifespan_returns_503_not_500() -> None:
    app = create_app(Settings(app_env=AppEnv.TEST))
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        response = await client.get("/health/ready")

    assert response.status_code == 503
