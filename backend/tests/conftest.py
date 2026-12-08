from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI

from app.common.config import AppEnv, Settings
from app.main import create_app


@pytest.fixture
def settings() -> Settings:
    return Settings(app_env=AppEnv.TEST)


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    return create_app(settings)


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    # raise_app_exceptions=False so the 500 handler's response is observable,
    # matching what a real ASGI server returns to clients.
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
        yield c
