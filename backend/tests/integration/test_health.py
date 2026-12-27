import httpx
import pytest

from app.common.config import AppEnv, Settings
from app.main import create_app


async def test_liveness_returns_ok_envelope(client: httpx.AsyncClient) -> None:
    response = await client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"success": True, "data": {"status": "ok"}}


async def test_versioned_api_prefix_is_mounted(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/v1/does-not-exist")

    assert response.status_code == 404
    assert response.json()["success"] is False


async def test_openapi_docs_available_in_development(client: httpx.AsyncClient) -> None:
    response = await client.get("/openapi.json")

    assert response.status_code == 200


@pytest.mark.parametrize("app_env", [AppEnv.STAGING, AppEnv.PRODUCTION])
async def test_openapi_docs_disabled_when_deployed(app_env: AppEnv) -> None:
    app = create_app(
        Settings(
            app_env=app_env,
            database_url="postgresql://u:p@db/wg",
            redis_url="redis://wg_api:pw@redis:6379/0",
            secret_key="x" * 48,
            encryption_keys="k1:" + "eHh4" * 10 + "eHg=",
            public_base_url="https://wg.example.com",
        )
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        assert (await client.get("/openapi.json")).status_code == 404
        assert (await client.get("/docs")).status_code == 404
        assert (await client.get("/health")).status_code == 200
